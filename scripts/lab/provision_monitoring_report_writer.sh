#!/usr/bin/env bash
# Lab only. Grant the monitoring job write access to its report prefix on training MinIO.
set -euo pipefail
context="${MONITORING_KUBE_CONTEXT:-mlops}"
namespace="${MONITORING_NAMESPACE:-kserve}"
name=monitoring-report-writer
user=crs-monitoring-reports
k() { kubectl --context "$context" "$@"; }
password="$(k -n "$namespace" get secret "$name" --ignore-not-found \
  -o jsonpath='{.data.AWS_SECRET_ACCESS_KEY}' | base64 -d)"
password="${password:-$(openssl rand -hex 32)}"

printf '%s\n' "$password" | k -n training-data exec -i deploy/training-minio -- sh -ec '
  IFS= read -r writer_password
  tmp=$(mktemp -d)
  trap '\''rm -f "$tmp/policy.json"; rmdir "$tmp" 2>/dev/null || true'\'' EXIT
  export MC_HOST_training="http://$MINIO_ROOT_USER:$MINIO_ROOT_PASSWORD@127.0.0.1:9000"
  printf "%s\n" '\''{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":["s3:PutObject"],"Resource":["arn:aws:s3:::credit-risk-snapshots/model-monitoring/reports/*"]}]}'\'' >"$tmp/policy.json"
  mc stat training/credit-risk-snapshots >/dev/null
  mc admin policy create training crs-monitoring-report-writer "$tmp/policy.json" >/dev/null
  mc admin user add training crs-monitoring-reports "$writer_password" >/dev/null
  mc admin policy attach training crs-monitoring-report-writer --user crs-monitoring-reports >/dev/null
'

printf '%s' "$password" | python3 -c '
import base64, json, sys
name, user = sys.argv[1:]
print(json.dumps({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name},
                  "type": "Opaque", "data": {
                    "AWS_ACCESS_KEY_ID": base64.b64encode(user.encode()).decode(),
                    "AWS_SECRET_ACCESS_KEY": base64.b64encode(sys.stdin.buffer.read()).decode(),
                  }}))
' "$name" "$user" | k -n "$namespace" apply --server-side --field-manager=crs-monitoring-bootstrap -f -
