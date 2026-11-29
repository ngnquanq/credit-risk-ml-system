#!/usr/bin/env python3
"""Sample the platform every INTERVAL seconds while a load test runs (lab host, standard library, needs kubectl).

Appends one JSON object per sample to OUT: consumer-group lag, kubectl top (nodes, pods), host memory, GPU,
Flink back pressure and checkpoints, pod restarts and not-Running pods, and the answer time of a bystander
service on the host (searxng). Writes OUT.guard (and keeps sampling) when a stop guard trips: node memory above 90 %, a pod
OOMKilled or Evicted. Touch OUT.stop to end it.

  OUT=~/crs-logs/lt/monitor.jsonl INTERVAL=30 python3 loadtest_monitor.py
"""
import json
import http.client
import os
import re
import subprocess
import time
import urllib.parse

OUT = os.path.expanduser(os.environ.get("OUT", "~/crs-logs/lt/monitor.jsonl"))
INTERVAL = int(os.environ.get("INTERVAL", "30"))
FLINK = ("kubectl", "exec", "-n", "data-services", "-i", "deploy/flink-jobmanager", "--", "python3", "-")
FLINK_SCRIPT = r"""
import json, urllib.request
def g(p): return json.load(urllib.request.urlopen("http://localhost:8081" + p, timeout=8))
out = {}
for j in g("/jobs/overview")["jobs"]:
    if j["state"] != "RUNNING":
        out[j["name"][-30:]] = {"state": j["state"]}
        continue
    jid, name = j["jid"], j["name"].split(".")[-1]
    d = g("/jobs/" + jid)
    bp = []
    for v in d["vertices"]:
        try:
            r = g("/jobs/%s/vertices/%s/backpressure" % (jid, v["id"]))
            bp.append({"status": r.get("backpressure-level"), "max_ratio": max([s.get("ratio", 0) for s in r.get("subtasks", [])] or [0])})
        except Exception as e:
            bp.append({"error": type(e).__name__})
    c = g("/jobs/%s/checkpoints" % jid)
    out[name] = {"state": "RUNNING", "backpressure": bp, "checkpoints": c.get("counts"),
                 "latest_duration_ms": ((c.get("latest") or {}).get("completed") or {}).get("end_to_end_duration")}
print(json.dumps(out))
"""


def bounded_http_get(url, *, timeout, max_bytes):
    """Read a bounded response from a direct HTTP(S) endpoint without redirects."""
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("endpoint must be a valid HTTP(S) URL") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("endpoint must be a valid HTTP(S) URL without embedded credentials")
    connection_type = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    connection = connection_type(parsed.hostname, port, timeout=timeout)
    target = parsed.path or "/"
    if parsed.query:
        target += "?" + parsed.query
    try:
        connection.request("GET", target)
        response = connection.getresponse()
        if not 200 <= response.status < 300:
            raise OSError(f"HTTP endpoint returned status {response.status}")
        return response.read(max_bytes)
    finally:
        connection.close()


def sh(*cmd, inp=None, timeout=40):
    try:
        return subprocess.run(cmd, input=inp, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:  # noqa: BLE001
        return ""


def lag():
    out, res = sh("kubectl", "exec", "-n", "data-services", "kafka-broker-0", "--", "kafka-consumer-groups",
                  "--bootstrap-server", "localhost:9092", "--describe", "--all-groups"), {}
    for line in out.splitlines():
        p = line.split()
        if len(p) >= 6 and p[0] != "GROUP" and re.fullmatch(r"\d+", p[2]):
            key = f"{p[0]}|{p[1]}"
            try:
                res[key] = res.get(key, 0) + (int(p[5]) if p[5].isdigit() else 0)
            except ValueError:
                pass
    return res


def top_pods():
    pods = {}
    for line in sh("kubectl", "top", "pod", "-A", "--no-headers").splitlines():
        p = line.split()
        if len(p) == 4:
            pods[f"{p[0]}/{p[1]}"] = [int(p[2].rstrip("m")), int(p[3].rstrip("Mi"))]
    return pods


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    base_restarts = None
    while not os.path.exists(OUT + ".stop"):
        t0 = time.time()
        node = sh("kubectl", "top", "node", "--no-headers").split()
        mem = sh("free", "-m").splitlines()[1].split()
        gpu = sh("nvidia-smi", "--query-gpu=utilization.gpu,memory.used", "--format=csv,noheader,nounits").strip()
        pods_raw = sh("kubectl", "get", "pods", "-A", "--no-headers", "-o",
                      "custom-columns=NS:.metadata.namespace,N:.metadata.name,S:.status.phase,R:.status.containerStatuses[*].restartCount,"
                      "W:.status.containerStatuses[*].lastState.terminated.reason,REASON:.status.reason")
        restarts, bad = {}, []
        for line in pods_raw.splitlines():
            p = line.split()
            if len(p) >= 4:
                restarts[f"{p[0]}/{p[1]}"] = sum(int(x) for x in p[3].split(",") if x.isdigit())
                if "OOMKilled" in line or "Evicted" in line:
                    bad.append(f"{p[0]}/{p[1]}")
        base_restarts = base_restarts or restarts
        try:
            t = time.time()
            bounded_http_get("http://127.0.0.1:8888", timeout=8, max_bytes=200)
            searx_ms = round((time.time() - t) * 1000)
        except Exception:  # noqa: BLE001
            searx_ms = -1
        flink = sh(*FLINK, inp=FLINK_SCRIPT, timeout=30)
        sample = {"ts": t0, "lag": lag(), "node": node[1:5] if len(node) >= 5 else node, "host_mem_used_mb": int(mem[2]),
                  "host_mem_avail_mb": int(mem[6]), "load1": os.getloadavg()[0], "gpu": gpu, "searxng_ms": searx_ms,
                  "pods": top_pods(), "restart_delta": {k: v - base_restarts.get(k, 0) for k, v in restarts.items() if v != base_restarts.get(k, 0)},
                  "oom_or_evicted": bad, "flink": json.loads(flink) if flink.strip().startswith("{") else flink[:200]}
        with open(OUT, "a") as f:
            f.write(json.dumps(sample) + "\n")
        node_pct = int(node[4].rstrip("%")) if len(node) >= 5 and node[4].rstrip("%").isdigit() else 0
        host_pct = 100 * int(mem[2]) / int(mem[1])
        if bad or node_pct > 90 or host_pct > 90:
            open(OUT + ".guard", "w").write(f"tripped at {time.time():.0f}: bad={bad} node_mem={node_pct}% host_mem={host_pct:.0f}%\n")
        time.sleep(max(0, INTERVAL - (time.time() - t0)))


if __name__ == "__main__":
    main()
