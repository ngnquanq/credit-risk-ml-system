#!/usr/bin/env bash
# TEST ONLY. Short status table of the test environment. Read-only; always exits 0.
set -uo pipefail
. "$(dirname "$0")/lib.sh"
row() { printf '%-26s %s\n' "$1" "$2"; }

row "minikube ($MINIKUBE_PROFILE)" "$(minikube status -p "$MINIKUBE_PROFILE" --format '{{.Host}}/{{.APIServer}}' 2>/dev/null || echo unknown)"
row "emulator" "$(bash "$ROOT/infra/emulator/run.sh" status 2>/dev/null | head -1)"
for d in model-serving/triton model-serving/promoter api-gateway/api-service feature-registry/feast-stream \
         data-services/flink-jobmanager; do
  ready="$(kubectl -n "${d%%/*}" get deploy "${d##*/}" -o jsonpath='{.status.readyReplicas}/{.spec.replicas}' 2>/dev/null || echo missing)"
  row "$d" "${ready:-0/?}"
done
jobs="$(flink_running_jobs)"
case "$jobs" in
  -1) row "flink running jobs" "unknown (job manager not reachable)" ;;
  0)  row "flink running jobs" "0  -> run: $FLINK_RESUBMIT_CMD" ;;
  *)  row "flink running jobs" "$jobs" ;;
esac
stale="$(ops_sql "select count(*) from applicant_identity where key_id like 'kms%'" 2>/dev/null || echo "?")"
row "applications with kms* PII" "$stale"
exit 0
