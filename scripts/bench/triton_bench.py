#!/usr/bin/env python3
"""Load generator for the Triton model `credit_risk` (gRPC). Run it inside the cluster.

Inputs are real model rows: a float32 .npy of shape (n, n_features) taken from the `x__*` columns of the
golden parquet of a model bundle. Rows are reused cyclically when a batch needs more rows than the file has.
Each worker uses its own connection and walks through different slices of the rows.

  python triton_bench.py --rows rows.npy --version 1 --duration 15 --batches 1,64,1024 --concurrency 1,8

Prints one JSON line per scenario: latency percentiles (client side, ms), requests/s, rows/s and the epoch
seconds of the timed window (t_start, t_end). GPU utilisation: sample `nvidia-smi --query-gpu=timestamp,
utilization.gpu,memory.used --format=csv -lms 500` on the host and cut it by those windows (see gpu_window.py).
With --metrics-url (Triton :8002, blocked by the NetworkPolicy from the kserve namespace) the script samples
nv_gpu_utilization and nv_gpu_memory_used_bytes itself.
"""
import argparse
import http.client
import json
import re
import threading
import time
import urllib.parse

import numpy as np
import tritonclient.grpc as grpc

GPU_UTIL = re.compile(r"^nv_gpu_utilization\{[^}]*\}\s+([0-9.eE+-]+)", re.M)
GPU_MEM = re.compile(r"^nv_gpu_memory_used_bytes\{[^}]*\}\s+([0-9.eE+-]+)", re.M)


def bounded_http_get(url, *, timeout, max_bytes):
    """Fetch a bounded response from a direct HTTP(S) endpoint without redirects."""
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("metrics endpoint must be a valid HTTP(S) URL") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("metrics endpoint must be a valid HTTP(S) URL without embedded credentials")
    connection_type = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    connection = connection_type(parsed.hostname, port, timeout=timeout)
    target = parsed.path or "/"
    if parsed.query:
        target += "?" + parsed.query
    try:
        connection.request("GET", target)
        response = connection.getresponse()
        if not 200 <= response.status < 300:
            raise OSError(f"metrics endpoint returned status {response.status}")
        return response.read(max_bytes)
    finally:
        connection.close()


def sample_gpu(metrics_url, stop, out):
    while not stop.is_set():
        try:
            text = bounded_http_get(metrics_url, timeout=2, max_bytes=2 * 1024 * 1024).decode()
            u, m = GPU_UTIL.search(text), GPU_MEM.search(text)
            if u and m:
                out.append((float(u.group(1)) * 100.0, float(m.group(1)) / 2**20))
        except (OSError, ValueError, http.client.HTTPException):
            pass
        stop.wait(0.5)


def run_scenario(args, rows, batch, conc, shap):
    n = len(rows)
    outputs = [grpc.InferRequestedOutput("output__0")]
    if shap:
        outputs.append(grpc.InferRequestedOutput("treeshap_output"))
    lat, errors, lock = [], [0], threading.Lock()
    stop_at = time.time() + args.duration
    ready = threading.Barrier(conc + 1)

    def worker(seed):
        client = grpc.InferenceServerClient(args.url)
        idx = (np.arange(batch)[None, :] + (seed * 7919 + np.arange(32)[:, None] * batch)) % n
        pool = []
        for ix in idx:
            x = np.ascontiguousarray(rows[ix])
            inp = grpc.InferInput("input__0", list(x.shape), "FP32")
            inp.set_data_from_numpy(x)
            pool.append(inp)
        for i in range(10):
            for attempt in range(10):  # the first call can hit a transient DNS timeout under load
                try:
                    client.infer(args.model, [pool[i % len(pool)]], model_version=args.version, outputs=outputs)
                    break
                except Exception:
                    time.sleep(1)
        ready.wait()
        mine, bad, i = [], 0, 0
        while time.time() < stop_at:
            t = time.perf_counter()
            try:
                client.infer(args.model, [pool[i % len(pool)]], model_version=args.version, outputs=outputs)
                mine.append(time.perf_counter() - t)
            except Exception:
                bad += 1
            i += 1
        with lock:
            lat.extend(mine)
            errors[0] += bad

    threads = [threading.Thread(target=worker, args=(s,)) for s in range(conc)]
    for t in threads:
        t.start()
    ready.wait()
    stop_ev, gpu = threading.Event(), []
    sampler = threading.Thread(target=sample_gpu, args=(args.metrics_url, stop_ev, gpu))
    if args.metrics_url:
        sampler.start()
    t0 = time.time()
    for t in threads:
        t.join()
    elapsed = time.time() - t0
    stop_ev.set()
    if args.metrics_url:
        sampler.join()
    a = np.array(lat) * 1000.0
    res = {"batch": batch, "conc": conc, "shap": shap, "n": int(len(a)), "errors": errors[0],
           "mean_ms": round(float(a.mean()), 2), "p50_ms": round(float(np.percentile(a, 50)), 2),
           "p95_ms": round(float(np.percentile(a, 95)), 2), "p99_ms": round(float(np.percentile(a, 99)), 2),
           "req_s": round(len(a) / elapsed, 1), "rows_s": round(len(a) * batch / elapsed, 1),
           "t_start": round(t0, 3), "t_end": round(t0 + elapsed, 3)}
    if gpu:
        g = np.array(gpu)
        res.update(gpu_util_mean=round(float(g[:, 0].mean()), 1), gpu_util_max=round(float(g[:, 0].max()), 1),
                   gpu_mem_mib_mean=round(float(g[:, 1].mean())), gpu_mem_mib_max=round(float(g[:, 1].max())),
                   gpu_samples=len(gpu))
    return res


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--rows", required=True, help=".npy float32 (n, n_features)")
    p.add_argument("--url", default="triton.model-serving.svc.cluster.local:8001")
    p.add_argument("--metrics-url", default="", help="Triton metrics URL; empty to skip")
    p.add_argument("--model", default="credit_risk")
    p.add_argument("--version", default="1")
    p.add_argument("--duration", type=float, default=15.0)
    p.add_argument("--batches", default="1,64,1024")
    p.add_argument("--concurrency", default="1,8")
    p.add_argument("--shap", default="0,1", help="0 = output__0 only, 1 = also treeshap_output")
    args = p.parse_args()
    rows = np.load(args.rows).astype(np.float32)
    for shap in [bool(int(s)) for s in args.shap.split(",")]:
        for conc in [int(c) for c in args.concurrency.split(",")]:
            for batch in [int(b) for b in args.batches.split(",")]:
                print(json.dumps(run_scenario(args, rows, batch, conc, shap)), flush=True)


if __name__ == "__main__":
    main()
