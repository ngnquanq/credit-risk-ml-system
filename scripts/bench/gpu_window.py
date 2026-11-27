#!/usr/bin/env python3
"""Mean and max GPU utilisation and memory per benchmark scenario.

  nvidia-smi --query-gpu=timestamp,utilization.gpu,memory.used --format=csv,noheader,nounits -lms 500 > smi.csv
  python3 gpu_window.py smi.csv bench.jsonl

The timestamps of nvidia-smi are local host time; the host and the pods share one clock.
"""
import datetime
import json
import sys

samples = []
for line in open(sys.argv[1]):
    p = [x.strip() for x in line.split(",")]
    if len(p) == 3:
        t = datetime.datetime.strptime(p[0], "%Y/%m/%d %H:%M:%S.%f").timestamp()
        samples.append((t, float(p[1]), float(p[2])))
for line in open(sys.argv[2]):
    if not line.startswith("{"):
        continue
    d = json.loads(line)
    w = [s for s in samples if d["t_start"] <= s[0] <= d["t_end"]]
    if w:
        u, m = [s[1] for s in w], [s[2] for s in w]
        print(json.dumps({"batch": d["batch"], "conc": d["conc"], "shap": d["shap"], "samples": len(w),
                          "util_mean": round(sum(u) / len(u), 1), "util_max": max(u),
                          "mem_mib_mean": round(sum(m) / len(m)), "mem_mib_max": max(m)}))
