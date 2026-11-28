#!/usr/bin/env bash
# Minikube's hostpath provisioner creates every volume root-owned (mode 0777) and a hostPath volume ignores fsGroup,
# so a non-root pod (Postgres uid 70, ClickHouse 101, Kafka 1000, ...) cannot chmod its data directory on a fresh
# cluster. Real storage (EBS, EFS) applies fsGroup itself. This lab-only helper gives each hostpath volume to the
# uid and fsGroup its pod declares. Run it after the StatefulSets are applied; it is idempotent.
# usage: scripts/lab/hostpath_ownership.sh [minikube-profile]   (default mlops)
set -euo pipefail
profile="${1:-mlops}"
kubectl get pods -A -o json | python3 -c '
import json, sys
for pod in json.load(sys.stdin)["items"]:
    sc = pod["spec"].get("securityContext", {})
    for vol in pod["spec"].get("volumes", []):
        claim = vol.get("persistentVolumeClaim", {}).get("claimName")
        if not claim:
            continue
        uid = sc.get("runAsUser") or next((c.get("securityContext", {}).get("runAsUser") for c in pod["spec"]["containers"] if c.get("securityContext", {}).get("runAsUser")), None)
        gid = sc.get("fsGroup") or uid
        if uid is None:
            continue
        print(pod["metadata"]["namespace"], claim, uid, gid)
' | sort -u | while read -r ns claim uid gid; do
  dir="/tmp/hostpath-provisioner/${ns}/${claim}"
  minikube -p "$profile" ssh -- "test -d '$dir' && sudo chown ${uid}:${gid} '$dir' && sudo chmod 2770 '$dir' && echo 'chown ${uid}:${gid} $dir'" || true
done
