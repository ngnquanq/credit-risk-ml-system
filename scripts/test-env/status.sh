#!/usr/bin/env bash
# TEST ONLY. Read-only status table for the pinned test cluster.
set -uo pipefail
. "$(dirname "$0")/lib.sh"
require_test_env
target_dirs
trap unpin_test_cluster EXIT
pin_test_cluster
row() { printf '%-26s %s\n' "$1" "$2"; }

row "minikube ($MINIKUBE_PROFILE)" "$(minikube status -p "$MINIKUBE_PROFILE" --format '{{.Host}}/{{.APIServer}}' 2>/dev/null || echo unknown)"
row "emulator" "$(bash "$ROOT/infra/emulator/run.sh" status 2>/dev/null | head -1)"
for d in model-serving/triton model-serving/promoter api-gateway/api-service feature-registry/feast-stream \
         data-services/flink-jobmanager; do
  ready="$(kubectl -n "${d%%/*}" get deploy "${d##*/}" -o jsonpath='{.status.readyReplicas}/{.spec.replicas}' 2>/dev/null || echo missing)"
  row "$d" "${ready:-0/?}"
done
flink_rc=0
"${PYTHON:-python3}" "$ROOT/scripts/test-env/flink_jobs.py" --target "$TARGET" >/dev/null 2>&1 || flink_rc=$?
case "$flink_rc" in
  0) row "required Flink jobs" "running" ;;
  2) row "required Flink jobs" "JobManager unreachable (check deploy/flink-jobmanager in data-services)" ;;
  *) row "required Flink jobs" "not ready (make test-env-flink-recover TARGET=$TARGET)" ;;
esac
kms_rows="$(ops_sql "select count(*) from applicant_identity where key_id like 'kms%'" 2>/dev/null || echo "?")"
row "applications with kms* PII" "$kms_rows"
exit 0
