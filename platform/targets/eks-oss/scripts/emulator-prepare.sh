#!/usr/bin/env bash
# TEST ONLY. Hand the AWS Emulator's CA and key pair to the cluster, so the eks-oss target can talk to it.
# Creates (idempotent, values never printed):
#   external-secrets: Secret aws-credentials, ConfigMaps eso-aws-endpoints and emulator-ca   (External Secrets Operator)
#   api-gateway, model-serving, kserve, feature-registry: ConfigMap emulator-ca (key ca.crt)  (AWS_CA_BUNDLE of the services)
#   model-serving: ConfigMap extra-ca (key ca.pem)                                            (Triton init container)
#   api-gateway: Secret aws-emulator-credentials                                              (boto3 for KMS)
# Env: EMULATOR_STATE_DIR (default ~/crs-logs/p0/emulator-home/9297; holds ca.pem and emulator_credentials), EMULATOR_URL.
set -euo pipefail
DIR="${EMULATOR_STATE_DIR:-$HOME/crs-logs/p0/emulator-home/9297}"
URL="${EMULATOR_URL:-https://192.168.49.50:9297}"
[ -s "$DIR/ca.pem" ] && [ -s "$DIR/emulator_credentials" ] || { echo "emulator state not found in $DIR (start it: infra/emulator/run.sh start)" >&2; exit 1; }
umask 077
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
python3 - "$DIR/emulator_credentials" "$tmp" <<'PY'
import configparser, pathlib, sys
cp = configparser.ConfigParser(); cp.read(sys.argv[1])
s = cp["default"] if "default" in cp else cp[cp.sections()[0]]
out = pathlib.Path(sys.argv[2])
(out / "ak").write_text(s["aws_access_key_id"]); (out / "sk").write_text(s["aws_secret_access_key"])
PY
for ns in external-secrets api-gateway model-serving kserve feature-registry; do
  kubectl create ns "$ns" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
  kubectl create configmap emulator-ca -n "$ns" --from-file=ca.crt="$DIR/ca.pem" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
done
kubectl create configmap extra-ca -n model-serving --from-file=ca.pem="$DIR/ca.pem" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl create configmap eso-aws-endpoints -n external-secrets --from-literal=SECRETSMANAGER_ENDPOINT="$URL" --from-literal=STS_ENDPOINT="$URL" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl create secret generic aws-credentials -n external-secrets --from-file=access-key-id="$tmp/ak" --from-file=secret-access-key="$tmp/sk" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl create secret generic aws-emulator-credentials -n api-gateway --from-file=AWS_ACCESS_KEY_ID="$tmp/ak" --from-file=AWS_SECRET_ACCESS_KEY="$tmp/sk" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
echo "emulator CA and credentials are in the cluster (namespaces: external-secrets api-gateway model-serving kserve feature-registry)"
