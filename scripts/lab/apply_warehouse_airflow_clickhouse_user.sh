#!/usr/bin/env bash
# Install the lab Airflow identity using its existing Kubernetes credential.
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
ns="${WAREHOUSE_NAMESPACE:-data-services}"
context="${WAREHOUSE_KUBE_CONTEXT:-mlops}"
network="${WAREHOUSE_CLIENT_NETWORK:-10.0.0.0/8}"
kubectl --context "$context" -n "$ns" get secret warehouse-airflow-secrets \
  -o jsonpath='{.data.CLICKHOUSE_PASSWORD}' |
  python3 -c '
import base64, hashlib, ipaddress, json, pathlib, sys
password = base64.b64decode(sys.stdin.read(), validate=True)
if not password:
    sys.exit("warehouse-airflow-secrets lacks CLICKHOUSE_PASSWORD")
xml = pathlib.Path(sys.argv[1]).read_text()
xml = xml.replace("@PASSWORD_SHA256@", hashlib.sha256(password).hexdigest())
xml = xml.replace("@CLIENT_NETWORK@", str(ipaddress.ip_network(sys.argv[2])))
print(json.dumps({"data": {"warehouse-airflow.xml": xml}}))
' "$root/platform/analytics/data-warehouse/warehouse-airflow.users.xml" "$network" |
  kubectl --context "$context" -n "$ns" patch cm clickhouse-extra-users --type=merge --patch-file=/dev/stdin
