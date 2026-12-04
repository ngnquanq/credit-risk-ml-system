#!/usr/bin/env bash
# Lab only. Let the retraining DAG's own MinIO identity (the key id in warehouse-airflow-secrets) read the monitoring reports and
# the published snapshots, and write policy review packages under model-monitoring/policy-review/. It stays unable to write
# snapshots. The MinIO root account is used only from inside the MinIO pod; nothing secret is printed.
# Companion: airflow-snapshots-policy.json records the INTENDED content of the ad hoc policy crs-airflow-snapshots (read of published
# snapshots). It was created by hand earlier and could not be read back without admin; the file is what the DAG needs, not a dump.
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
policy="$root/platform/ml/training-data-storage/snapshot-writer/airflow-evidence-policy.json"
user="$(kubectl -n data-services get secret warehouse-airflow-secrets -o jsonpath='{.data.AWS_ACCESS_KEY_ID}' | base64 -d)"
{ printf '%s\n' "$user"; cat "$policy"; } | kubectl -n training-data exec -i deploy/training-minio -- sh -ec '
  IFS= read -r airflow_user
  tmp=$(mktemp -d); trap "rm -rf $tmp" EXIT
  cat > "$tmp/policy.json"
  export MC_HOST_training="http://$MINIO_ROOT_USER:$MINIO_ROOT_PASSWORD@127.0.0.1:9000"
  mc admin policy create training crs-airflow-evidence "$tmp/policy.json" >/dev/null
  mc admin policy attach training crs-airflow-evidence --user "$airflow_user" >/dev/null 2>&1 || true
  mc admin user info training "$airflow_user" | grep -E "PolicyName|Status"'
