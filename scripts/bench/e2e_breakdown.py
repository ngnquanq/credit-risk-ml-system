"""Join the submit times with the stage timestamps and print the latency breakdown (lab use, standard library).

One application produces three feature_ready events (application, dwh, external) and so three scoring events and
three decision rows. The first path ends at the decision made on the application features alone, the last path at
the decision made after the external features arrived (all inputs present).

Inputs (files, all produced on the lab host, see scripts/bench/e2e_collect.sh):
  submits.jsonl     output of submit_applications.py
  db.tsv            public_id, sk_id_curr, decision epochs comma-separated (psql -At, epoch seconds)
  <topic>.txt       kafka-console-consumer --property print.timestamp=true print.value=true --from-beginning, one
                    line per record: "CreateTime:<ms><TAB><json value>". Topics: cdc, feature_ready, scoring.

  python3 e2e_breakdown.py submits.jsonl db.tsv cdc.txt feature_ready.txt scoring.txt
"""
import json
import re
import statistics
import sys


def load_topic(path):
    out = {}
    for line in open(path):
        m = re.match(r"CreateTime:(\d+)\s+(.*)$", line.strip())
        if not m:
            continue
        sk = re.search(r'"sk_id_curr"\s*:\s*"?(\d+)"?', m.group(2))
        if sk:
            out.setdefault(sk.group(1), []).append(int(m.group(1)) / 1000.0)
    return {k: sorted(v) for k, v in out.items()}


def pct(v, p):
    v = sorted(v)
    return v[min(len(v) - 1, int(round(p / 100 * (len(v) - 1))))]


def main():
    subs = {json.loads(l)["id"]: json.loads(l) for l in open(sys.argv[1]) if l.strip()}
    db = {}
    for l in open(sys.argv[2]):
        p = l.rstrip("\n").split("\t")
        if len(p) == 3 and p[2]:
            db[p[0]] = (p[1], sorted(float(x) for x in p[2].split(",")))
    cdc, fr, sc = (load_topic(p) for p in sys.argv[3:6])
    rows = []
    for pid, s in subs.items():
        if pid not in db:
            print("no decision for", pid)
            continue
        sk, dec = db[pid]
        t0 = s["submit_response_epoch"]
        c = [x for x in cdc.get(sk, []) if x >= t0 - 5]
        f = [x for x in fr.get(sk, []) if x >= t0 - 5]
        q = [x for x in sc.get(sk, []) if x >= t0 - 5]
        if not (c and f and q):
            print("missing stage for", pid, len(c), len(f), len(q))
            continue
        nxt = lambda xs, t: min((x for x in xs if x >= t - 0.05), default=xs[-1])
        rows.append({
            "total_first_decision": dec[0] - t0, "total_last_decision": dec[-1] - t0,
            "submit_to_cdc": c[0] - t0, "cdc_to_first_feature_ready": f[0] - c[0],
            "first_feature_ready_to_scoring": nxt(q, f[0]) - f[0], "first_scoring_to_decision_row": nxt(dec, nxt(q, f[0])) - nxt(q, f[0]),
            "cdc_to_last_feature_ready": f[-1] - c[0],
            "last_feature_ready_to_scoring": q[-1] - f[-1], "last_scoring_to_decision_row": dec[-1] - q[-1],
            "submit_ms": s["submit_ms"], "events": (len(f), len(q), len(dec))})
    print("n =", len(rows), " events per application (feature_ready, scoring, decision rows):",
          sorted(set(r["events"] for r in rows)))
    for k in rows[0]:
        if k in ("events", "submit_ms"):
            continue
        v = [r[k] for r in rows]
        print(f"{k:34s} mean {statistics.mean(v):7.3f} p50 {pct(v,50):7.3f} p95 {pct(v,95):7.3f} max {max(v):7.3f} s")
    v = [r["submit_ms"] for r in rows]
    print(f"{'submit response (ms)':34s} mean {statistics.mean(v):7.1f} p50 {pct(v,50):7.1f} p95 {pct(v,95):7.1f} max {max(v):7.1f}")


if __name__ == "__main__":
    main()
