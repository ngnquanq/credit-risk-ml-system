#!/usr/bin/env python3
"""Per-step summary of a full-flow load test (standard library only).

  python3 loadtest_report.py submits.jsonl decisions.tsv [monitor.jsonl]

submits.jsonl   output of loadtest_open_loop.py (one line per request)
decisions.tsv   public_id, sk_id_curr, decision epochs comma separated, one line per application of the run:
                select a.public_id, a.sk_id_curr, string_agg(extract(epoch from l.created_at)::text, ',' order by l.id)
                from loan_applications a left join application_status_log l on l.sk_id_curr = a.sk_id_curr
                 and l.status in ('approved','rejected','manual_review') where a.created_at >= <run start> group by 1, 2
monitor.jsonl   optional, output of loadtest_monitor.py (adds resource peaks and lag per step)

An application can have repeated decision rows when duplicate source updates cause repeated readiness events.
"first" is the first final decision row and "last" is the last observed duplicate. Latency is measured from
the submit response. Use `hc.feature_ready` events separately to prove 3/3 source coordination; a status row
could also be a timeout or dead-letter fallback.
"""
import json
import sys
from collections import Counter, defaultdict


def pct(v, p):
    v = sorted(v)
    return v[min(len(v) - 1, int(round(p / 100 * (len(v) - 1))))] if v else float("nan")


def main():
    with open(sys.argv[1]) as request_file:
        reqs = [json.loads(line) for line in request_file if line.strip()]
    dec = {}
    with open(sys.argv[2]) as decision_file:
        for line in decision_file:
            parts = line.rstrip("\n").split("\t")
            if len(parts) == 3:
                dec[parts[0]] = sorted(float(x) for x in parts[2].split(",")) if parts[2] else []
    steps = defaultdict(list)
    for r in reqs:
        steps[r["step"]].append(r)
    print("step | rate | sched s | requests | ok 201 | errors by status | submit p50/p95/p99 ms (from schedule) | decided (at least one final row) | with duplicate rows | rows per app | first-decision s p50/p95/max | last-decision s p50/p95/max | p50 first, first vs last third of step")
    for s in sorted(steps):
        rs = sorted(steps[s], key=lambda r: r["sched"])
        ok = [r for r in rs if r["status"] == 201]
        errs = Counter(str(r["status"]) + (":" + (r["err"] or "")[:60] if r["status"] != 201 else "") for r in rs if r["status"] != 201)
        lat = [r["ms_from_sched"] for r in rs]
        first, last, duplicates, rows_total = [], [], 0, 0
        for r in ok:
            d = [x for x in dec.get(r["id"], [])]
            if d:
                first.append(d[0] - r["done"])
                last.append(d[-1] - r["done"])
            duplicates += len(d) > 1
            rows_total += len(d)
        third = max(1, len(ok) // 3)
        early = [d[0] - r["done"] for r in ok[:third] if (d := dec.get(r["id"], []))]
        late = [d[0] - r["done"] for r in ok[-third:] if (d := dec.get(r["id"], []))]
        span = rs[-1]["sched"] - rs[0]["sched"] if len(rs) > 1 else 0
        print(f"{s} | {rs[0]['rate']} | {span:.0f} | {len(rs)} | {len(ok)} | {dict(errs) or '-'} | "
              f"{pct(lat,50):.0f}/{pct(lat,95):.0f}/{pct(lat,99):.0f} | {len(first)} ({100*len(first)/max(1,len(ok)):.1f}%) | {duplicates} ({100*duplicates/max(1,len(ok)):.1f}%) | {rows_total/max(1,len(ok)):.2f} | "
              f"{pct(first,50):.2f}/{pct(first,95):.2f}/{max(first or [float('nan')]):.2f} | {pct(last,50):.2f}/{pct(last,95):.2f}/{max(last or [float('nan')]):.2f} | "
              f"{pct(early,50):.2f} vs {pct(late,50):.2f}")
    if len(sys.argv) > 3:
        with open(sys.argv[3]) as monitor_file:
            mon = [json.loads(line) for line in monitor_file if line.strip()]
        bounds = {s: (min(r["sched"] for r in steps[s]), max(r["done"] for r in steps[s])) for s in steps}
        print("\nstep | peak pod CPU (millicores, pod) top3 | peak pod mem MiB top3 | max lag (group|topic) top3 | host mem used MB max | gpu max util % | searxng ms max")
        for s in sorted(steps):
            a, b = bounds[s]
            win = [m for m in mon if a <= m["ts"] <= b + 30]
            if not win:
                continue
            cpu, mem, lag = {}, {}, {}
            for m in win:
                for k, (c, mm) in m["pods"].items():
                    cpu[k] = max(cpu.get(k, 0), c)
                    mem[k] = max(mem.get(k, 0), mm)
                for k, v in m["lag"].items():
                    lag[k] = max(lag.get(k, 0), v)
            def top(values):
                return ", ".join(
                    f"{key.split('/')[-1][:34]} {value}"
                    for key, value in sorted(values.items(), key=lambda item: -item[1])[:3]
                )
            gpu = max((int(m["gpu"].split(",")[0]) for m in win if m["gpu"]), default=0)
            print(f"{s} | {top(cpu)} | {top(mem)} | {top(lag)} | {max(m['host_mem_used_mb'] for m in win)} | {gpu} | {max(m['searxng_ms'] for m in win)}")


if __name__ == "__main__":
    main()
