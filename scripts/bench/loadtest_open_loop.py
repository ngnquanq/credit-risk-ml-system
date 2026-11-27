#!/usr/bin/env python3
"""Open-loop load generator for the full application flow (lab use, standard library only).

Submits self-service applications through the real Loan API at a fixed arrival rate. Arrivals are scheduled
on a clock, not after the previous response, so a slow API shows up as latency measured from the scheduled
time (no coordinated omission). One set of documents (3 uploads, made once by `prepare`) is reused by every
application: the API only checks that each named object belongs to the caller and exists in storage.

  prepare   TOKEN=... API_URL=http://127.0.0.1:18000 UPLOAD_BASE=http://127.0.0.1:19000 \
              python3 loadtest_open_loop.py prepare > docs.json
  run       API_URL=http://api-service.api-gateway.svc.cluster.local TOKEN_FILE=/token/token DOCS=docs.json \
              OUT=/out/submits.jsonl STEPS=10:300,25:300,50:300,100:600 python3 loadtest_open_loop.py run

STEPS is rate:seconds,... The token file is re-read when it changes (access tokens live 5 minutes). Touch the
file STOP_FILE (default /out/stop) to end the run early. One JSON line per request goes to OUT:
  step, rate, sched (epoch), sent (epoch), done (epoch), status, ms_from_sched, ms_from_sent, id, err
"""
import http.client
import json
import os
import queue
import secrets
import sys
import threading
import time
import urllib.parse

DOCS_SLOTS = ((2, "image/jpeg"), (15, "image/png"), (3, "application/pdf"))


def prepare() -> None:
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "e2e"))
    import api_flow as flow

    ids = {}
    for slot, ctype in DOCS_SLOTS:
        status, policy = flow.presign(slot, ctype)
        assert status == 200, f"presign {status}"
        assert flow.upload(policy, flow.random_document(), ctype) in (200, 201, 204)
        ids[f"document_id_{slot}"] = policy["document_id"]
    print(json.dumps(ids))


def payload(docs: dict) -> bytes:
    return json.dumps({
        "birth_date": "1990-05-15", "amt_income_total": 180000000, "amt_credit": 40000000,
        "name_income_type": "Working", "name_education_type": "Higher education",
        "name_family_status": "Married", "name_housing_type": "House / apartment", "bureau_consent": True,
        "applicant": {"full_name": "Load Applicant " + secrets.token_hex(3),
                      "citizen_id": "0" + "".join(secrets.choice("0123456789") for _ in range(11)),
                      "phone": "09" + "".join(secrets.choice("0123456789") for _ in range(8))},
        "document_ids": docs}).encode()


class Runner:
    def __init__(self):
        u = urllib.parse.urlsplit(os.environ["API_URL"])
        self.host, self.port = u.hostname, u.port or 80
        self.token_file = os.environ["TOKEN_FILE"]
        self.docs = json.load(open(os.environ["DOCS"]))
        self.out = open(os.environ["OUT"], "a", buffering=1)
        self.stop_file = os.environ.get("STOP_FILE", "/out/stop")
        self.lock = threading.Lock()
        self.token, self.token_mtime = "", 0.0
        self.q = queue.Queue()
        self.local = threading.local()

    def refresh_token(self):
        try:
            m = os.stat(self.token_file).st_mtime
            if m != self.token_mtime:
                self.token, self.token_mtime = open(self.token_file).read().strip(), m
        except OSError:
            pass

    def conn(self):
        c = getattr(self.local, "c", None)
        if c is None:
            c = self.local.c = http.client.HTTPConnection(self.host, self.port, timeout=30)
        return c

    def worker(self):
        while True:
            item = self.q.get()
            if item is None:
                return
            step, rate, sched = item
            body, rec = payload(self.docs), {"step": step, "rate": rate, "sched": sched, "id": None, "err": None}
            rec["sent"] = time.time()
            rec["retries"] = 0
            for attempt in (0, 1):
                try:
                    rec["err"] = None
                    c = self.conn()
                    c.request("POST", "/api/v1/applications", body,
                              {"Content-Type": "application/json", "Authorization": "Bearer " + self.token})
                    r = c.getresponse()
                    raw = r.read()
                    rec["status"] = r.status
                    if r.status == 201:
                        rec["id"] = json.loads(raw)["id"]
                    else:
                        rec["err"] = raw.decode(errors="replace")[:160]
                    break
                except (BrokenPipeError, ConnectionResetError, http.client.RemoteDisconnected, http.client.CannotSendRequest) as exc:
                    # the server closed an idle keep-alive connection before this request: reconnect once
                    self.local.c = None
                    rec["retries"] = attempt + 1
                    rec["status"], rec["err"] = 0, type(exc).__name__
                except Exception as exc:  # noqa: BLE001 - a failed request is a data point, not a crash
                    rec["status"], rec["err"] = 0, type(exc).__name__
                    self.local.c = None
                    break
            rec["done"] = time.time()
            rec["ms_from_sched"] = round((rec["done"] - sched) * 1000, 1)
            rec["ms_from_sent"] = round((rec["done"] - rec["sent"]) * 1000, 1)
            with self.lock:
                self.out.write(json.dumps(rec) + "\n")

    def run(self, steps):
        threads = [threading.Thread(target=self.worker, daemon=True) for _ in range(int(os.environ.get("WORKERS", "500")))]
        for t in threads:
            t.start()
        self.refresh_token()
        for idx, (rate, seconds) in enumerate(steps):
            print(f"step {idx} {rate} rps for {seconds}s start {time.time():.0f}", flush=True)
            t0 = time.time()
            n = int(rate * seconds)
            for i in range(n):
                sched = t0 + i / rate
                delay = sched - time.time()
                if delay > 0:
                    time.sleep(delay)
                if i % rate == 0:
                    self.refresh_token()
                    if os.path.exists(self.stop_file):
                        print("stop file seen, ending", flush=True)
                        return self.finish(threads)
                self.q.put((idx, rate, sched))
            print(f"step {rate} rps end {time.time():.0f} queued backlog {self.q.qsize()}", flush=True)
        self.finish(threads)

    def finish(self, threads):
        deadline = time.time() + 60
        while self.q.qsize() and time.time() < deadline:
            time.sleep(0.5)
        for _ in threads:
            self.q.put(None)
        time.sleep(2)
        print("done", flush=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["prepare"]:
        prepare()
    else:
        steps = [tuple(int(x) for x in s.split(":")) for s in os.environ["STEPS"].split(",")]
        Runner().run(steps)
