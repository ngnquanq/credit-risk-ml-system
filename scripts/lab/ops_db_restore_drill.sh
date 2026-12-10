#!/usr/bin/env bash
# Disaster recovery drill for the operational database (ops-postgres, namespace data-services). Run on the lab host (kubectl access).
#
#   scripts/lab/ops_db_restore_drill.sh t0        record live row counts and newest timestamps, then take a backup now (T0)
#   scripts/lab/ops_db_restore_drill.sh restore   restore the latest backup into a SCRATCH Postgres in namespace ops-db-drill,
#                                                 verify it, measure RTO/RPO, delete the scratch namespace
#   scripts/lab/ops_db_restore_drill.sh restore --replay-erasures  also replay authoritative erasures onto scratch only
#
# The live database is never written. The scratch Postgres gets its own generated password (shell variable, stdin only), the
# restore reads the bucket through the read-only identity Secret ops-db-restore-reader-credentials (copied into the scratch
# namespace, which is deleted at the end). Prints counts, ids and timings only; the evidence JSON goes to a mode-600 file.
# Verifies: table row counts against the backup manifest, SHA-256 of every dump, the hash-chained audit trail on the copy,
# personal data still ciphertext and readable with the live KEKs (counts only), erased applicants still erased (ADR-0027).
set -euo pipefail
umask 077
mode="${1:-}"
replay_erasures_opt_in=no
case "$mode" in
  t0) [ "$#" -eq 1 ] || { echo "usage: $0 t0|restore [--replay-erasures]" >&2; exit 2; } ;;
  restore)
    [ "$#" -le 2 ] || { echo "usage: $0 t0|restore [--replay-erasures]" >&2; exit 2; }
    if [ "$#" -eq 2 ]; then
      [ "$2" = "--replay-erasures" ] || { echo "usage: $0 t0|restore [--replay-erasures]" >&2; exit 2; }
      replay_erasures_opt_in=yes
    fi
    ;;
  *) echo "usage: $0 t0|restore [--replay-erasures]" >&2; exit 2 ;;
esac
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
NS=data-services
SCRATCH=ops-db-drill
EVID_DIR="${DRILL_EVIDENCE_DIR:-$HOME/crs-logs}"
T0_FILE="$EVID_DIR/ops-db-drill-t0.json"
mkdir -p "$EVID_DIR"
now() { date -u +%Y-%m-%dT%H:%M:%SZ; }
say() { echo "$(now) $*" | tee -a "$EVID_DIR/lab-b.txt"; }

live_counts() { # database -> json {table: rows} for the public schema, read from the live pod
  kubectl -n "$NS" exec ops-postgres-0 -- sh -c 'exec psql -U "$POSTGRES_USER" -d "$0" -Atc "select coalesce(json_object_agg(table_name, (xpath(\$\$/row/c/text()\$\$, query_to_xml(format(\$\$select count(*) as c from %I.%I\$\$, table_schema, table_name), false, true, \$\$\$\$)))[1]::text::bigint), json_build_object()) from information_schema.tables where table_schema = \$\$public\$\$ and table_type = \$\$BASE TABLE\$\$"' "$1"
}
live_newest() {
  kubectl -n "$NS" exec ops-postgres-0 -- sh -c 'exec psql -U "$POSTGRES_USER" -d operations -Atc "select coalesce(max(created_at)::text, \$\$\$\$) from loan_applications"'
}
live_audit_newest() {
  kubectl -n "$NS" exec ops-postgres-0 -- sh -c 'exec psql -U "$POSTGRES_USER" -d audit -Atc "select coalesce(max(id)::text, \$\$0\$\$) || \$\$ \$\$ || coalesce(max(occurred_at)::text, \$\$\$\$) from audit_event"'
}

if [ "$mode" = t0 ]; then
  ops="$(live_counts operations)"; aud="$(live_counts audit)"
  app="$(live_newest)"; aud_new="$(live_audit_newest)"
  t0="$(now)"
  say "T0 live snapshot: loan_applications newest created_at=$app; audit_event newest=$aud_new"
  (cd "$ROOT" && make --no-print-directory k8s-ops-db-backup-now) >/dev/null
  prefix="$(kubectl -n "$NS" get jobs -l app=ops-db-backup --sort-by=.metadata.creationTimestamp -o name | tail -1)"
  say "T0 backup finished ($prefix)"
  python3 - "$T0_FILE" "$t0" "$ops" "$aud" "$app" "$aud_new" <<'PY'
import json, sys
path, t0, ops, aud, app, aud_new = sys.argv[1:]
json.dump({"t0": t0, "operations": json.loads(ops), "audit": json.loads(aud), "newest_application": app, "newest_audit": aud_new},
          open(path, "w"), indent=1)
PY
  say "T0 evidence written to $T0_FILE"
  exit 0
fi

# ---------------------------------------------------------------- restore drill
T_START="$(date +%s)"; START_ISO="$(now)"
pw="$(head -c 36 /dev/urandom | base64 | tr -d '/+=\n' | head -c 32)"
cleanup() { kubectl delete ns "$SCRATCH" --ignore-not-found --wait=true >/dev/null 2>&1 || true; }
trap cleanup EXIT
kubectl delete ns "$SCRATCH" --ignore-not-found --wait=true >/dev/null
say "restore drill start: scratch namespace $SCRATCH"
kubectl create ns "$SCRATCH" >/dev/null
kubectl label ns "$SCRATCH" pod-security.kubernetes.io/enforce=baseline purpose=ops-db-restore-drill >/dev/null
printf '%s' "$pw" | kubectl -n "$SCRATCH" create secret generic scratch-pg --from-file=POSTGRES_PASSWORD=/dev/stdin >/dev/null
printf 'postgresql://ops_admin:%s@scratch-postgres.%s.svc.cluster.local:5432/audit' "$pw" "$SCRATCH" | \
  kubectl -n "$SCRATCH" create secret generic scratch-audit-dsn --from-file=AUDIT_DB_DSN=/dev/stdin >/dev/null
# the read-only restore identity, copied by value (the secret half through a pipe, never on a command line)
ak="$(kubectl -n "$NS" get secret ops-db-restore-reader-credentials -o jsonpath='{.data.AWS_ACCESS_KEY_ID}' | base64 -d)"
kubectl -n "$NS" get secret ops-db-restore-reader-credentials -o jsonpath='{.data.AWS_SECRET_ACCESS_KEY}' | base64 -d | \
  kubectl -n "$SCRATCH" create secret generic restore-reader --from-literal=AWS_ACCESS_KEY_ID="$ak" --from-file=AWS_SECRET_ACCESS_KEY=/dev/stdin >/dev/null

kubectl -n "$SCRATCH" apply -f - >/dev/null <<'YAML'
apiVersion: apps/v1
kind: Deployment
metadata: {name: scratch-postgres}
spec:
  replicas: 1
  strategy: {type: Recreate}
  selector: {matchLabels: {app: scratch-postgres}}
  template:
    metadata: {labels: {app: scratch-postgres}}
    spec:
      automountServiceAccountToken: false
      securityContext: {runAsNonRoot: true, runAsUser: 70, runAsGroup: 70, fsGroup: 70, seccompProfile: {type: RuntimeDefault}}
      containers:
        - name: postgres
          image: postgres:15-alpine
          imagePullPolicy: IfNotPresent
          env:
            - {name: POSTGRES_USER, value: ops_admin}
            - {name: PGDATA, value: /var/lib/postgresql/data/pgdata}  # a subdirectory: the emptyDir root is not owned by uid 70
            - name: POSTGRES_PASSWORD
              valueFrom: {secretKeyRef: {name: scratch-pg, key: POSTGRES_PASSWORD}}
          ports: [{containerPort: 5432}]
          readinessProbe: {exec: {command: [pg_isready, -U, ops_admin]}, periodSeconds: 2}
          securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: [ALL]}}
          resources: {requests: {cpu: 200m, memory: 256Mi}, limits: {memory: 1Gi}}
          volumeMounts:
            - {name: data, mountPath: /var/lib/postgresql/data}
            - {name: run, mountPath: /var/run/postgresql}
            - {name: tmp, mountPath: /tmp}
      volumes:
        - {name: data, emptyDir: {}}
        - {name: run, emptyDir: {}}
        - {name: tmp, emptyDir: {}}
---
apiVersion: v1
kind: Service
metadata: {name: scratch-postgres}
spec:
  selector: {app: scratch-postgres}
  ports: [{port: 5432}]
YAML
kubectl -n "$SCRATCH" rollout status deploy/scratch-postgres --timeout=300s >/dev/null
say "scratch Postgres ready"

kubectl -n "$SCRATCH" apply -f - >/dev/null <<'YAML'
apiVersion: batch/v1
kind: Job
metadata: {name: restore}
spec:
  backoffLimit: 0
  template:
    spec:
      restartPolicy: Never
      automountServiceAccountToken: false
      securityContext: {runAsNonRoot: true, runAsUser: 70, runAsGroup: 70, fsGroup: 70, seccompProfile: {type: RuntimeDefault}}
      initContainers:
        - name: fetch
          image: bitnamilegacy/minio:2025.7.23-debian-12-r3
          imagePullPolicy: IfNotPresent
          env:
            - {name: HOME, value: /tmp}
            - {name: MC_CONFIG_DIR, value: /tmp/.mc}
            - name: AWS_ACCESS_KEY_ID
              valueFrom: {secretKeyRef: {name: restore-reader, key: AWS_ACCESS_KEY_ID}}
            - name: AWS_SECRET_ACCESS_KEY
              valueFrom: {secretKeyRef: {name: restore-reader, key: AWS_SECRET_ACCESS_KEY}}
          command:
            - sh
            - -ec
            - |
              export MC_HOST_b="http://${AWS_ACCESS_KEY_ID}:${AWS_SECRET_ACCESS_KEY}@data-minio-server.data-services.svc.cluster.local:9000"
              mc=/opt/bitnami/minio-client/bin/mc
              $mc cp --quiet b/ops-db-backups/latest.json /work/latest.json >/dev/null
              prefix=$(sed -n 's/.*"prefix": *"\([^"]*\)".*/\1/p' /work/latest.json)
              echo "$prefix" > /work/PREFIX
              $mc cp --quiet --recursive "b/ops-db-backups/$prefix/" /work/ >/dev/null
          securityContext: {runAsUser: 1001, allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: [ALL]}}
          resources: {requests: {cpu: 50m, memory: 64Mi}, limits: {memory: 256Mi}}
          volumeMounts: [{name: work, mountPath: /work}, {name: tmp, mountPath: /tmp}]
      containers:
        - name: restore
          image: postgres:15-alpine
          imagePullPolicy: IfNotPresent
          env:
            - {name: PGHOST, value: scratch-postgres}
            - {name: PGUSER, value: ops_admin}
            - name: PGPASSWORD
              valueFrom: {secretKeyRef: {name: scratch-pg, key: POSTGRES_PASSWORD}}
          command:
            - sh
            - -ec
            - |
              cd /work
              sha256sum -c SHA256SUMS
              for f in operations.dump audit.dump globals.sql.gz; do
                want=$(sed -n "/\"$f\"/s/.*\"sha256\": *\"\([0-9a-f]*\)\".*/\1/p" manifest.json)
                have=$(sha256sum "$f" | cut -d' ' -f1)
                [ "$want" = "$have" ] || { echo "manifest digest mismatch for $f"; exit 1; }
              done
              echo "checksums: SHA256SUMS and manifest agree"
              gunzip -c globals.sql.gz | psql -q -d postgres -v ON_ERROR_STOP=0 >/dev/null 2>/tmp/globals.err || true
              echo "globals applied ($(grep -c ERROR /tmp/globals.err || true) benign errors, e.g. roles that already exist)"
              createdb operations
              createdb audit
              pg_restore --exit-on-error --no-owner -d operations operations.dump
              pg_restore --exit-on-error --no-owner -d audit audit.dump
              echo "restored prefix $(cat PREFIX)"
              echo MANIFEST_BEGIN; cat manifest.json; echo MANIFEST_END
          securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: [ALL]}}
          resources: {requests: {cpu: 100m, memory: 128Mi}, limits: {memory: 512Mi}}
          volumeMounts: [{name: work, mountPath: /work}, {name: tmp, mountPath: /tmp}]
      volumes:
        - {name: work, emptyDir: {}}
        - {name: tmp, emptyDir: {}}
YAML
kubectl -n "$SCRATCH" wait --for=condition=complete job/restore --timeout=900s >/dev/null
T_RESTORED="$(date +%s)"
kubectl -n "$SCRATCH" logs job/restore -c restore > "$EVID_DIR/ops-db-restore.log"
say "restore finished in $((T_RESTORED - T_START)) s: $(grep -E 'checksums|restored prefix' "$EVID_DIR/ops-db-restore.log" | tr '\n' ' ')"

# ---- verification
scratch_counts() { # database
  kubectl -n "$SCRATCH" exec deploy/scratch-postgres -- sh -c 'exec psql -U ops_admin -d "$0" -Atc "select coalesce(json_object_agg(table_name, (xpath(\$\$/row/c/text()\$\$, query_to_xml(format(\$\$select count(*) as c from %I.%I\$\$, table_schema, table_name), false, true, \$\$\$\$)))[1]::text::bigint), json_build_object()) from information_schema.tables where table_schema = \$\$public\$\$ and table_type = \$\$BASE TABLE\$\$"' "$1"
}
sed -n '/^MANIFEST_BEGIN$/,/^MANIFEST_END$/p' "$EVID_DIR/ops-db-restore.log" | sed '1d;$d' > "$EVID_DIR/ops-db-manifest.json"
S_OPS="$(scratch_counts operations)"; S_AUD="$(scratch_counts audit)"
S_NEWEST="$(kubectl -n "$SCRATCH" exec deploy/scratch-postgres -- psql -U ops_admin -d operations -Atc "select coalesce(max(created_at)::text, '') from loan_applications")"
L_OPS="$(live_counts operations)"; L_AUD="$(live_counts audit)"; L_NEWEST="$(live_newest)"; L_AUD_NEWEST="$(live_audit_newest)"

kubectl -n "$SCRATCH" apply -f - >/dev/null <<'YAML'
apiVersion: batch/v1
kind: Job
metadata: {name: audit-verify}
spec:
  backoffLimit: 0
  template:
    spec:
      restartPolicy: Never
      automountServiceAccountToken: false
      securityContext: {runAsNonRoot: true, runAsUser: 10001, runAsGroup: 10001, seccompProfile: {type: RuntimeDefault}}
      containers:
        - name: verify
          image: ngnquanq/credit-risk-consumers:dev
          imagePullPolicy: IfNotPresent
          command: [python, -m, audit.verify_job]
          env:
            - name: AUDIT_DB_DSN
              valueFrom: {secretKeyRef: {name: scratch-audit-dsn, key: AUDIT_DB_DSN}}
          securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: [ALL]}}
          resources: {requests: {cpu: 50m, memory: 64Mi}, limits: {memory: 256Mi}}
          volumeMounts: [{name: tmp, mountPath: /tmp}]
      volumes: [{name: tmp, emptyDir: {}}]
YAML
AUDIT_OK=yes
kubectl -n "$SCRATCH" wait --for=condition=complete job/audit-verify --timeout=300s >/dev/null 2>&1 || AUDIT_OK=NO
kubectl -n "$SCRATCH" logs job/audit-verify > "$EVID_DIR/ops-db-audit-verify.log" 2>&1 || true
say "audit chain verification on the copy: ok=$AUDIT_OK ($(tail -1 "$EVID_DIR/ops-db-audit-verify.log" | cut -c1-200))"

if [ "$replay_erasures_opt_in" = yes ]; then
  drill_public_id="${DRILL_ERASURE_PUBLIC_ID:-}"
  [ -n "$drill_public_id" ] || { echo "refusing erasure replay: set DRILL_ERASURE_PUBLIC_ID to the synthetic fixture UUID" >&2; exit 2; }
  python3 -c 'from uuid import UUID; import sys; UUID(sys.argv[1])' "$drill_public_id" || {
    echo "refusing erasure replay: DRILL_ERASURE_PUBLIC_ID must be a UUID" >&2; exit 2;
  }
  # Read the read-only chain-verifier DSN into shell memory. It is sent only over stdin to the API pod.
  drill_audit_dsn="$(kubectl -n api-gateway get secret audit-secrets -o jsonpath='{.data.verifier-dsn}' | base64 -d)"
  [ -n "$drill_audit_dsn" ] || { echo "refusing erasure replay: audit verifier DSN is empty" >&2; exit 1; }
  drill_ops_dsn="postgresql+asyncpg://ops_admin:${pw}@scratch-postgres.${SCRATCH}.svc.cluster.local:5432/operations"
  replay_erasures_once() {
    {
      printf '%s\n%s\n%s\n' "$drill_ops_dsn" "$drill_audit_dsn" "$drill_public_id"
      cat "$ROOT/scripts/ops/replay_erasures.py"
    } | kubectl -n api-gateway exec -i deploy/api-service -- python -c '
import os, sys
os.environ["DATABASE_URL"] = sys.stdin.readline().rstrip("\n")
os.environ["AUDIT_DB_DSN"] = sys.stdin.readline().rstrip("\n")
target = sys.stdin.readline().rstrip("\n")
sys.argv = ["replay_erasures.py", "--apply", "--no-storage", "--require-drill-target", target]
__file__ = "/app/scripts/ops/replay_erasures.py"
source = sys.stdin.read()
exec(compile(source, __file__, "exec"), globals())
'
  }
  REPLAY_FIRST="$(replay_erasures_once)"
  printf '%s\n' "$REPLAY_FIRST" | python3 -c '
import json, sys
r = json.load(sys.stdin)
assert r.get("audit_chain_verified") is True, "authoritative audit chain was not verified"
assert r.get("audit_erasures", 0) > 0, "no authoritative erasures found"
assert r.get("replayed", 0) >= 1, "the requested fixture was not replayed from this pre-erasure backup"
print("first replay: chain verified; replayed=%s already_erased=%s" % (r.get("replayed"), r.get("already_erased")))
'
  REPLAY_SECOND="$(replay_erasures_once)"
  printf '%s\n' "$REPLAY_SECOND" | python3 -c '
import json, sys
r = json.load(sys.stdin)
assert r.get("audit_chain_verified") is True, "authoritative audit chain was not verified on second invocation"
assert r.get("replayed") == 0 and r.get("needs_replay") == 0, "second replay was not idempotent"
print("second replay: chain verified; replayed=0; idempotent")
'
  say "authoritative erasure replay applied to scratch operations DB only (no-storage; two verified invocations)"
fi

MAXID="$(kubectl -n "$SCRATCH" exec deploy/scratch-postgres -- psql -U ops_admin -d operations -Atc "select coalesce(max(id),0) from applicant_identity")"
PII="$( { printf '{"dsn":"postgresql+asyncpg://ops_admin:%s@scratch-postgres.%s.svc.cluster.local:5432/operations","audit_dsn":"postgresql+asyncpg://ops_admin:%s@scratch-postgres.%s.svc.cluster.local:5432/audit","kms_sample":%s,"max_id":%s}\n' \
  "$pw" "$SCRATCH" "$pw" "$SCRATCH" "${KMS_SAMPLE:-300}" "$MAXID"; cat "$ROOT/scripts/lab/ops_db_pii_check.py"; } | \
  kubectl -n api-gateway exec -i deploy/api-service -- python -c 'import sys,json; cfg=json.loads(sys.stdin.readline()); exec(sys.stdin.read())' )"
say "PII and erasure check: $PII"


T_VERIFIED="$(date +%s)"; END_ISO="$(now)"

python3 - "$T0_FILE" "$EVID_DIR/ops-db-manifest.json" "$S_OPS" "$S_AUD" "$L_OPS" "$L_AUD" "$S_NEWEST" "$L_NEWEST" "$L_AUD_NEWEST" \
  "$AUDIT_OK" "$PII" "$START_ISO" "$END_ISO" "$((T_RESTORED - T_START))" "$((T_VERIFIED - T_START))" "$EVID_DIR/ops-db-drill-evidence.json" <<'PY'
import json, sys
(t0f, mf, s_ops, s_aud, l_ops, l_aud, s_new, l_new, l_aud_new, audit_ok, pii, start, end, t_restore, t_verify, out) = sys.argv[1:]
manifest = json.load(open(mf))
try:
    t0 = json.load(open(t0f))
except OSError:
    t0 = None
res = {"started": start, "finished": end, "rto_restored_s": int(t_restore), "rto_verified_s": int(t_verify),
       "backup_prefix": manifest["prefix"], "backup_created_at": manifest["created_at"], "audit_chain_verified": audit_ok == "yes",
       "pii": json.loads(pii)}
def diff(a, b):
    return {k: [a.get(k), b.get(k)] for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)}
res["counts_vs_manifest_mismatch"] = {"operations": diff(manifest["row_counts"]["operations"], json.loads(s_ops)),
                                      "audit": diff(manifest["row_counts"]["audit"], json.loads(s_aud))}
res["counts_vs_t0_snapshot_mismatch"] = None if t0 is None else {"operations": diff(t0["operations"], json.loads(s_ops)),
                                                                  "audit": diff(t0["audit"], json.loads(s_aud))}
res["rows_in_live_not_in_copy"] = {"operations": {k: json.loads(l_ops).get(k, 0) - v for k, v in json.loads(s_ops).items() if json.loads(l_ops).get(k, 0) != v},
                                   "audit": {k: json.loads(l_aud).get(k, 0) - v for k, v in json.loads(s_aud).items() if json.loads(l_aud).get(k, 0) != v}}
res["newest_application"] = {"backup_manifest": manifest["newest"]["loan_applications.created_at"], "copy": s_new, "live_now": l_new}
res["newest_audit"] = {"backup_manifest": manifest["newest"]["audit_event"], "live_now": l_aud_new}
res["t0"] = None if t0 is None else {"t0": t0["t0"], "newest_application": t0["newest_application"], "newest_audit": t0["newest_audit"]}
json.dump(res, open(out, "w"), indent=1)
print(json.dumps(res, indent=1))
PY
say "drill evidence: $EVID_DIR/ops-db-drill-evidence.json; tearing down $SCRATCH"
