#!/usr/bin/env bash
# Create (idempotently) the MinIO user `snapshot-writer`, limited by policy.json to the credit-risk-snapshots bucket, and its
# Secret `snapshot-writer-credentials` (AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY) in the namespace training-data.
# The retraining DAG keeps its read-only identity; only a one-off Job that mounts this Secret publishes snapshots.
# The MinIO root account is used from inside the MinIO pod (its own environment) and never leaves it. Nothing secret is printed;
# a generated password passes through a mode-600 temp file that is deleted on exit.
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
ns="${SNAPSHOT_NAMESPACE:-training-data}"
deploy="${SNAPSHOT_MINIO_DEPLOY:-training-minio}"
secret=snapshot-writer-credentials
policy="$root/platform/ml/training-data-storage/snapshot-writer/policy.json"
tmp="$(mktemp -d)"; chmod 700 "$tmp"; trap 'rm -rf "$tmp"' EXIT
umask 077
if kubectl -n "$ns" get secret "$secret" >/dev/null 2>&1; then
  kubectl -n "$ns" get secret "$secret" -o jsonpath='{.data.AWS_SECRET_ACCESS_KEY}' | base64 -d > "$tmp/pw"
else
  head -c 36 /dev/urandom | base64 | tr -d '/+=\n' | head -c 32 > "$tmp/pw"
fi
chmod 600 "$tmp/pw"
{ cat "$tmp/pw"; echo; cat "$policy"; } | kubectl -n "$ns" exec -i "deploy/$deploy" -- sh -c '
  set -e
  export MC_CONFIG_DIR="$(mktemp -d)"; trap "rm -rf $MC_CONFIG_DIR /tmp/snapshot-writer-policy.json" EXIT
  IFS= read -r pw
  cat > /tmp/snapshot-writer-policy.json
  mc alias set local http://localhost:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
  mc admin policy create local snapshot-writer /tmp/snapshot-writer-policy.json >/dev/null
  mc admin user add local snapshot-writer "$pw" >/dev/null
  mc admin policy attach local snapshot-writer --user snapshot-writer >/dev/null 2>&1 || true
  mc admin user info local snapshot-writer | grep -E "PolicyName|Status"'
kubectl -n "$ns" create secret generic "$secret" --from-literal=AWS_ACCESS_KEY_ID=snapshot-writer \
  --from-file=AWS_SECRET_ACCESS_KEY="$tmp/pw" --dry-run=client -o yaml | kubectl -n "$ns" apply -f - >/dev/null
echo "snapshot-writer ready; Secret $ns/$secret"
