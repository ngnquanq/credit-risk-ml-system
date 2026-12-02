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
  step, rate, burst, sched (epoch), sent (epoch), done (epoch), status, ms_from_sched, ms_from_sent, id, err

Applicants. Without a sample file every application carries one fixed profile. With --sample FILE (or SAMPLE_FILE),
FILE is the Kaggle application_train.csv and each application is built from a randomly drawn row: income, credit,
income type, education, family status, housing type and a birth date derived from DAYS_BIRTH. The API takes the
Kaggle amounts as they are (the pipeline passes AMT_* straight to the model, no currency conversion exists in the
repo), so none is applied here. Rows whose categories the API does not accept (for example Unemployed, family
status Unknown) are left out. Name, citizen id and phone are always synthetic. --sample-seed fixes the draw.

Bursts. The STEPS schedule is one burst. `--bursts N --burst-seconds S --gap-seconds G` repeats it N times with G
idle seconds between bursts; S, when given, replaces the seconds of every step. Default: one burst as written, so
STEPS=15:30 with --bursts 20 --gap-seconds 120 sends 9,000 applications in about 50 minutes.
"""
from __future__ import annotations

import csv
import http.client
import json
import os
import queue
import random
import secrets
import sys
import threading
import time
import urllib.parse
from datetime import date, timedelta

DOCS_SLOTS = ((2, "image/jpeg"), (15, "image/png"), (3, "application/pdf"))

# Kaggle category -> API category (None = the API has no such value; the row is not used).
INCOME_TYPES = {"Working": "Working", "Commercial associate": "Commercial associate", "Pensioner": "Pensioner",
                "State servant": "State servant", "Businessman": "Businessman"}
EDUCATION_TYPES = {k: k for k in ("Secondary / secondary special", "Higher education", "Incomplete higher",
                                  "Lower secondary", "Academic degree")}
FAMILY_STATUSES = {k: k for k in ("Single / not married", "Married", "Civil marriage", "Widow", "Separated")}
HOUSING_TYPES = {"House / apartment": "House / apartment", "Rented apartment": "Rented apartment", "With parents": "With parents",
                 "Municipal apartment": "Municipal apartment", "Office apartment": "Office apartment",
                 "Co-op apartment": "Co-op apartment"}
SAMPLE_COLUMNS = ("AMT_INCOME_TOTAL", "AMT_CREDIT", "NAME_INCOME_TYPE", "NAME_EDUCATION_TYPE", "NAME_FAMILY_STATUS",
                  "NAME_HOUSING_TYPE", "DAYS_BIRTH")


def applicant_from_row(row: dict, today: date | None = None) -> dict | None:
    """The API fields for one Kaggle application_train row, or None when the row cannot be sent as it is."""
    try:
        income, credit, days_birth = float(row["AMT_INCOME_TOTAL"]), float(row["AMT_CREDIT"]), int(float(row["DAYS_BIRTH"]))
        fields = {"name_income_type": INCOME_TYPES[row["NAME_INCOME_TYPE"]],
                  "name_education_type": EDUCATION_TYPES[row["NAME_EDUCATION_TYPE"]],
                  "name_family_status": FAMILY_STATUSES[row["NAME_FAMILY_STATUS"]],
                  "name_housing_type": HOUSING_TYPES[row["NAME_HOUSING_TYPE"]]}
    except (KeyError, ValueError, TypeError):
        return None
    if income <= 0 or credit <= 0 or days_birth >= 0:
        return None
    return {"birth_date": ((today or date.today()) + timedelta(days=days_birth)).isoformat(),
            "amt_income_total": round(income, 2), "amt_credit": round(credit, 2), **fields}


def load_sample(path: str) -> list[dict]:
    """Usable applicants from application_train.csv (only the columns above are read)."""
    with open(path, newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        missing = [c for c in SAMPLE_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise SystemExit(f"{path}: missing columns {missing}")
        today = date.today()
        rows = [a for a in (applicant_from_row(r, today) for r in reader) if a]
    if not rows:
        raise SystemExit(f"{path}: no usable rows")
    return rows


FIXED_PROFILE = {"birth_date": "1990-05-15", "amt_income_total": 180000000, "amt_credit": 40000000,
                 "name_income_type": "Working", "name_education_type": "Higher education",
                 "name_family_status": "Married", "name_housing_type": "House / apartment"}


def parse_steps(text: str) -> list[tuple[int, int]]:
    return [tuple(int(x) for x in s.split(":")) for s in text.split(",")]


def schedule(steps: list[tuple[int, int]], bursts: int = 1, burst_seconds: int | None = None,
             gap_seconds: int = 0) -> list[tuple[int, int, int, int]]:
    """Flat plan of (burst, rate, seconds, gap_before_seconds); seconds is replaced by burst_seconds when given."""
    plan = []
    for burst in range(bursts):
        for i, (rate, seconds) in enumerate(steps):
            plan.append((burst, rate, burst_seconds or seconds, gap_seconds if burst and i == 0 else 0))
    return plan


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


def payload(docs: dict, profile: dict | None = None) -> bytes:
    return json.dumps({
        **(profile or FIXED_PROFILE), "bureau_consent": True,
        "applicant": {"full_name": "Load Applicant " + secrets.token_hex(3),
                      "citizen_id": "0" + "".join(secrets.choice("0123456789") for _ in range(11)),
                      "phone": "09" + "".join(secrets.choice("0123456789") for _ in range(8))},
        "document_ids": docs}).encode()


class Runner:
    def __init__(self, sample: list[dict] | None = None, seed: int | None = None):
        self.sample, self.rng = sample, random.Random(seed)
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

    def draw(self) -> dict | None:
        if not self.sample:
            return None
        with self.lock:
            return self.rng.choice(self.sample)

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
            step, rate, burst, sched = item
            body = payload(self.docs, self.draw())
            rec = {"step": step, "rate": rate, "burst": burst, "sched": sched, "id": None, "err": None}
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

    def run(self, plan):
        threads = [threading.Thread(target=self.worker, daemon=True) for _ in range(int(os.environ.get("WORKERS", "500")))]
        for t in threads:
            t.start()
        self.refresh_token()
        for idx, (burst, rate, seconds, gap) in enumerate(plan):
            if gap:
                print(f"gap {gap}s before burst {burst}", flush=True)
                if self.wait(gap):
                    return self.finish(threads)
            print(f"burst {burst} step {idx} {rate} rps for {seconds}s start {time.time():.0f}", flush=True)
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
                self.q.put((idx, rate, burst, sched))
            print(f"step {rate} rps end {time.time():.0f} queued backlog {self.q.qsize()}", flush=True)
        self.finish(threads)

    def wait(self, seconds: float) -> bool:
        """Sleep through a gap, keeping the token fresh; True when the stop file appeared."""
        end = time.time() + seconds
        while time.time() < end:
            self.refresh_token()
            if os.path.exists(self.stop_file):
                print("stop file seen, ending", flush=True)
                return True
            time.sleep(min(5, max(0.0, end - time.time())))
        return False

    def finish(self, threads):
        deadline = time.time() + 60
        while self.q.qsize() and time.time() < deadline:
            time.sleep(0.5)
        for _ in threads:
            self.q.put(None)
        time.sleep(2)
        print("done", flush=True)


def main(argv: list[str]) -> None:
    import argparse

    if argv[:1] == ["prepare"]:
        return prepare()
    p = argparse.ArgumentParser(description="Open-loop load run (see the module docstring); STEPS and the other settings come from the environment.")
    p.add_argument("command", choices=["run"])
    p.add_argument("--sample", default=os.environ.get("SAMPLE_FILE"), help="Kaggle application_train.csv; omit for the fixed profile")
    p.add_argument("--sample-seed", type=int, default=None)
    p.add_argument("--bursts", type=int, default=1)
    p.add_argument("--burst-seconds", type=int, default=None, help="replaces the seconds of every step")
    p.add_argument("--gap-seconds", type=int, default=0)
    a = p.parse_args(argv)
    if a.bursts < 1 or a.gap_seconds < 0 or (a.burst_seconds is not None and a.burst_seconds < 1):
        p.error("--bursts >= 1, --burst-seconds >= 1 and --gap-seconds >= 0")
    plan = schedule(parse_steps(os.environ["STEPS"]), a.bursts, a.burst_seconds, a.gap_seconds)
    Runner(load_sample(a.sample) if a.sample else None, a.sample_seed).run(plan)


if __name__ == "__main__":
    main(sys.argv[1:])
