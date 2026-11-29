#!/usr/bin/env python3
"""Latency of the scoring service POST /v1/score-by-id at a fixed concurrency (lab use, standard library).

  python3 score_bench.py http://127.0.0.1:18080 <seconds> <concurrency> <sk_id_curr>[,<sk_id_curr>...]

Run it on the lab host with: kubectl port-forward -n kserve pod/<scoring pod> 18080:8080
Prints one JSON line: n, errors, mean/p50/p95/p99 in ms, requests/s, and the model versions seen.
"""
import collections
import json
import statistics
import sys
import threading
import time
import urllib.parse
import urllib.request

url, seconds, conc, ids = sys.argv[1], float(sys.argv[2]), int(sys.argv[3]), sys.argv[4].split(",")
try:
    parsed_url = urllib.parse.urlsplit(url)
except ValueError as exc:
    raise SystemExit("scoring URL must be an HTTP(S) URL") from exc
if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
    raise SystemExit("scoring URL must be an HTTP(S) URL")
url = url.rstrip("/")


class HTTPOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Keep scoring requests and redirects on HTTP(S) endpoints."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            target = urllib.parse.urlsplit(newurl)
            source = urllib.parse.urlsplit(req.full_url)
        except ValueError:
            return None
        if target.scheme not in {"http", "https"} or not target.netloc:
            return None
        if source.scheme == "https" and target.scheme != "https":
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


HTTP_OPENER = urllib.request.build_opener(HTTPOnlyRedirectHandler())
lat, versions, errors, kinds, lock = [], collections.Counter(), [0], collections.Counter(), threading.Lock()


def worker(k):
    mine, bad, i = [], 0, k
    while time.time() < stop:
        body = json.dumps({"sk_id_curr": ids[i % len(ids)]}).encode()
        req = urllib.request.Request(url + "/v1/score-by-id", data=body, headers={"content-type": "application/json"})
        t = time.perf_counter()
        try:
            d = json.load(HTTP_OPENER.open(req, timeout=5))
            mine.append((time.perf_counter() - t) * 1000)
            with lock:
                versions[str(d.get("model_version"))] += 1
        except Exception as exc:
            bad += 1
            with lock:
                kinds[type(exc).__name__ + ":" + str(exc)[:60]] += 1
        i += 1
    with lock:
        lat.extend(mine)
        errors[0] += bad


for _ in range(20):  # warm-up
    HTTP_OPENER.open(urllib.request.Request(url + "/v1/score-by-id", data=json.dumps({"sk_id_curr": ids[0]}).encode(),
                                            headers={"content-type": "application/json"}), timeout=5).read()
stop = time.time() + seconds
t0 = time.time()
threads = [threading.Thread(target=worker, args=(k,)) for k in range(conc)]
[t.start() for t in threads]
[t.join() for t in threads]
el = time.time() - t0
lat.sort()
q = lambda p: round(lat[min(len(lat) - 1, int(p / 100 * len(lat)))], 2)
print(json.dumps({"conc": conc, "n": len(lat), "errors": errors[0], "mean_ms": round(statistics.mean(lat), 2), "p50_ms": q(50),
                  "p95_ms": q(95), "p99_ms": q(99), "req_s": round(len(lat) / el, 1), "versions": dict(versions), "error_kinds": dict(kinds)}))
