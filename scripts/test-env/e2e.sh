#!/usr/bin/env bash
# TEST ONLY. End-to-end check of the test environment: api_flow.py plus the functional checks of the load test.
# Prints a JSON summary on stdout (progress goes to stderr) and exits non-zero when any check fails.
# Exit codes: 0 all passed, 1 a check failed, 3 Flink has no running jobs (nothing submitted).
set -uo pipefail
. "$(dirname "$0")/lib.sh"
require_test_env
target_dirs
HERE="$(dirname "$0")"
PYTHON="${PYTHON:-$(command -v python3 || command -v python)}"
TOKEN_FILE="${TOKEN_FILE:-$HOME/.crs-e2e-token}"; export TOKEN_FILE
WORK="$(mktemp -d)"; chmod 700 "$WORK"
PF_API=""; IDENTITY_ENABLED=0
cleanup() {
  [ -n "$PF_API" ] && kill "$PF_API" 2>/dev/null
  if [ "$IDENTITY_ENABLED" = 1 ]; then
    bash "$ROOT/scripts/lab/api_flow_identity.sh" down >&2 || warn "api_flow_identity.sh down failed: run it by hand"
  fi
  rm -rf "$WORK"
  unpin_test_cluster
}
trap cleanup EXIT
pin_test_cluster
exec 3>&1; exec 1>&2   # progress to stderr, JSON to fd 3

flink_rc=0
"$PYTHON" "$ROOT/scripts/test-env/flink_jobs.py" --target "$TARGET" || flink_rc=$?
if [ "$flink_rc" -ne 0 ]; then
  if [ "$flink_rc" -eq 2 ]; then
    echo '{"passed": false, "reason": "Flink JobManager is unreachable; job state unknown", "checks": []}' >&3
  else
    flink_user_step
    echo '{"passed": false, "reason": "required Flink jobs are not running", "checks": []}' >&3
  fi
  exit 3
fi

log "api_flow_identity.sh up"
# Topic names come from the contract file (tests/unit/infra/test_topics.py forbids writing them out here).
topic() { sed -n "s/^$1=//p" "$ROOT/contracts/topics/topics.env"; }
TOPIC_READY="$(topic TOPIC_FEATURE_READY)"; TOPIC_DLQ="$(topic TOPIC_ENRICHMENT_DLQ)"
TOPIC_SCORING="$(topic TOPIC_SCORING)"
[ -n "$TOPIC_READY" ] && [ -n "$TOPIC_DLQ" ] && [ -n "$TOPIC_SCORING" ] || die "topic names not found in contracts/topics/topics.env"

FR_START="$(topic_probe offsets "$TOPIC_READY")" || die "cannot read ready topic offsets on $TARGET"
SCORING_START="$(topic_probe offsets "$TOPIC_SCORING")" || die "cannot read scoring topic offsets on $TARGET"
FR0="$("$PYTHON" -c 'import json,sys; print(sum(json.loads(sys.argv[1]).values()))' "$FR_START")"
DLQ0="$(topic_end_offset "$TOPIC_DLQ")" || die "cannot read dlq topic offsets on $TARGET"

: "${APPLICANT_PORTAL_CLIENT_SECRET:?Set the lab applicant portal client secret before running this smoke test}"
IDENTITY_ENABLED=1
bash "$ROOT/scripts/lab/api_flow_identity.sh" up || die "api_flow_identity.sh up failed"
T0="$(ops_sql "select to_char(now() at time zone 'utc', 'YYYY-MM-DD HH24:MI:SS.US')")"

kubectl port-forward -n api-gateway svc/api-service 18000:80 >/dev/null 2>&1 & PF_API=$!
sleep 3
log "scripts/e2e/api_flow.py"
# The presigned upload URLs point at the emulator's S3 endpoint (https, its own CA), so the client must trust that CA.
SSL_CERT_FILE="$EMULATOR_STATE_DIR/ca.pem" API_URL=http://127.0.0.1:18000 TOKEN="$(cat "$TOKEN_FILE")" "$PYTHON" "$ROOT/scripts/e2e/api_flow.py" | tee "$WORK/api_flow.out"
echo "${PIPESTATUS[0]}" > "$WORK/api_flow.rc"

log "waiting for the decisions (up to 120 s)"
for _ in $(seq 1 60); do
  n="$(ops_sql "select count(*) from loan_applications a where a.created_at > '$T0'::timestamp at time zone 'utc' and exists (select 1 from application_status_log s where s.sk_id_curr = a.sk_id_curr and s.automated_decision)")"
  total="$(ops_sql "select count(*) from loan_applications where created_at > '$T0'::timestamp at time zone 'utc'")"
  [ "$total" -gt 0 ] && [ "$n" = "$total" ] && break
  sleep 2
done
sleep 5  # a duplicate decision or readiness event would show up in this window
ops_sql "select s.sk_id_curr || ' ' || count(*) from application_status_log s join loan_applications a on a.sk_id_curr = s.sk_id_curr
         where a.created_at > '$T0'::timestamp at time zone 'utc' and s.automated_decision group by s.sk_id_curr" | awk '{print $2}' > "$WORK/decision_rows.txt"
ops_sql "select count(*) from loan_applications where created_at > '$T0'::timestamp at time zone 'utc'" > "$WORK/apps.txt"
FR1="$(topic_end_offset "$TOPIC_READY")" || die "cannot read ready topic offsets on $TARGET"
DLQ1="$(topic_end_offset "$TOPIC_DLQ")" || die "cannot read dlq topic offsets on $TARGET"
echo "$((FR1 - FR0))" > "$WORK/feature_ready.txt"
echo "$((DLQ1 - DLQ0))" > "$WORK/dlq.txt"

log "PII readable through the API"
APP_ID="$("$PYTHON" "$HERE/e2e_summary.py" app-id < "$WORK/api_flow.out" || true)"
if [ -n "$APP_ID" ]; then
  if topic_probe find "$TOPIC_READY" "$FR_START" "$APP_ID" &&
     topic_probe find "$TOPIC_SCORING" "$SCORING_START" "$APP_ID"; then
    echo "ok" > "$WORK/stream_events.txt"
  fi
  API_URL=http://127.0.0.1:18000 TOKEN="$(cat "$TOKEN_FILE")" "$PYTHON" "$HERE/e2e_summary.py" pii "$APP_ID" > "$WORK/pii.txt" || echo "error" > "$WORK/pii.txt"
else
  echo "no application id" > "$WORK/pii.txt"
fi

log "Triton model loaded from S3"
args="$(kubectl -n model-serving get deploy triton -o jsonpath='{.spec.template.spec.containers[*].args}{.spec.template.spec.containers[*].command}' 2>/dev/null)"
case "$args" in *s3://*) echo "s3" > "$WORK/triton_source.txt" ;; *) echo "other" > "$WORK/triton_source.txt" ;; esac
kubectl exec -n model-serving deploy/triton -- sh -c \
  'curl -s -X POST localhost:8000/v2/repository/index 2>/dev/null || python3 -c "import urllib.request;print(urllib.request.urlopen(urllib.request.Request(\"http://localhost:8000/v2/repository/index\",method=\"POST\"),timeout=5).read().decode())"' \
  > "$WORK/triton_index.json" 2>/dev/null || echo "[]" > "$WORK/triton_index.json"

for namespace in api-gateway data-services feature-registry kserve model-serving; do
  kubectl get pods -n "$namespace" --field-selector=status.phase=Running \
    -o 'jsonpath={range .items[*]}{.metadata.namespace}{"/"}{.metadata.name}{"\t"}{range .status.containerStatuses[?(@.ready==true)]}{.imageID}{" "}{end}{"\n"}{end}' \
    >> "$WORK/runtime-images.txt" || die "cannot capture image evidence for $namespace"
done
"$PYTHON" "$HERE/e2e_summary.py" summary --dir "$WORK" --target "$TARGET" >&3
rc=$?
exit "$rc"
