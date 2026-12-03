#!/usr/bin/env bash
# O7: encrypt Kubernetes Secrets at rest in etcd on the lab (Minikube). Idempotent: run it again after a rotation or
# after `minikube start` recreated the API server manifest.
#
#   scripts/security/etcd_encryption.sh [--rotate] [--no-rewrite]
#
# What it does (run on the lab host with minikube and kubectl):
#   1. keeps the key ring in a mode-600 file ($ETCD_KEY_DIR/etcd-encryption.keys, one "name base64" line per key, first = writes);
#      created on the first run, never printed;
#   2. renders an EncryptionConfiguration (aescbc, then identity so unencrypted old data stays readable) and copies it into
#      the node at /var/lib/minikube/certs/encryption-config.yaml (mode 600) when it changed;
#   3. makes sure kube-apiserver runs with --encryption-provider-config (manifest edit, the same flag
#      `minikube start --extra-config=apiserver.encryption-provider-config=...` sets) and records that extra-config in the
#      profile, so a later `minikube start` / `make k8s-up` keeps it; restarts the API server only when something changed;
#   4. rewrites every Secret so it is stored with the new key: kubectl get secrets -A -o json | kubectl replace -f -;
#   5. proves one Secret is encrypted: etcdctl shows the k8s:enc: prefix. The value is never printed.
# --rotate puts a new key first and keeps the old ones for reading. After the rewrite, delete the old line from the key
# file and run the script again, which rewrites everything once more with the new key only.
set -euo pipefail
umask 077
PROFILE="${MINIKUBE_PROFILE:-mlops}"
KEY_DIR="${ETCD_KEY_DIR:-$HOME/crs-keys-store}"
KEYS="$KEY_DIR/etcd-encryption.keys"
NODE_CFG="/var/lib/minikube/certs/encryption-config.yaml"
MANIFEST="/etc/kubernetes/manifests/kube-apiserver.yaml"
FLAG="--encryption-provider-config=$NODE_CFG"
ROTATE=0; REWRITE=1
for a in "$@"; do
  case "$a" in --rotate) ROTATE=1;; --no-rewrite) REWRITE=0;; *) echo "unknown argument $a" >&2; exit 2;; esac
done
log() { printf '%s %s\n' "$(date -u +%H:%M:%SZ)" "$*"; }
node() { minikube -p "$PROFILE" ssh -- "$@"; }
W="$(mktemp -d)"; chmod 700 "$W"; trap 'rm -rf "$W"' EXIT

mkdir -p "$KEY_DIR"; chmod 700 "$KEY_DIR"
if [ ! -s "$KEYS" ] || [ "$ROTATE" = 1 ]; then
  name="key$(date -u +%Y%m%d%H%M%S)"
  { printf '%s %s\n' "$name" "$(openssl rand -base64 32)"; [ -s "$KEYS" ] && cat "$KEYS"; } > "$W/keys.new" || true
  mv "$W/keys.new" "$KEYS"; chmod 600 "$KEYS"
  log "key ring now has $(wc -l < "$KEYS") key(s); new key id $name"
fi

{
  echo "apiVersion: apiserver.config.k8s.io/v1"
  echo "kind: EncryptionConfiguration"
  echo "resources:"
  echo "  - resources: [secrets]"
  echo "    providers:"
  echo "      - aescbc:"
  echo "          keys:"
  while read -r name secret; do echo "            - {name: $name, secret: $secret}"; done < "$KEYS"
  echo "      - identity: {}"
} > "$W/encryption-config.yaml"
chmod 600 "$W/encryption-config.yaml"

CHANGED=0
want="$(openssl dgst -sha256 < "$W/encryption-config.yaml" | awk '{print $NF}')"
have="$(node "sudo sha256sum $NODE_CFG 2>/dev/null" | awk '{print $1}' | tr -d '\r' || true)"
if [ "$want" != "$have" ]; then
  minikube -p "$PROFILE" cp "$W/encryption-config.yaml" /tmp/encryption-config.yaml
  node "sudo install -o root -g root -m 600 /tmp/encryption-config.yaml $NODE_CFG && sudo rm -f /tmp/encryption-config.yaml"
  CHANGED=1; log "encryption config copied into the node (mode 600)"
fi

if ! node "sudo grep -q -- '- $FLAG' $MANIFEST"; then
  node "sudo sed -i '/^    --encryption-provider-config=/d' $MANIFEST"   # repair a flag line written without its dash
  node "sudo sed -i '0,/- kube-apiserver/s##- kube-apiserver\n    - $FLAG#' $MANIFEST"
  CHANGED=1; log "kube-apiserver manifest now carries $FLAG"
fi

# keep the flag across `minikube start`: the same entry --extra-config=apiserver.encryption-provider-config=... writes
PROFILE_JSON="$HOME/.minikube/profiles/$PROFILE/config.json"
if [ -f "$PROFILE_JSON" ] && ! grep -q 'encryption-provider-config' "$PROFILE_JSON"; then
  cp -p "$PROFILE_JSON" "$PROFILE_JSON.bak-before-encryption"
  python3 - "$PROFILE_JSON" "$NODE_CFG" <<'PY'
import json, sys
path, cfg = sys.argv[1:]
data = json.load(open(path))
opts = data["KubernetesConfig"].setdefault("ExtraOptions", []) or []
opts.append({"Component": "apiserver", "Key": "encryption-provider-config", "Value": cfg})
data["KubernetesConfig"]["ExtraOptions"] = opts
json.dump(data, open(path, "w"), indent=2)
PY
  log "extra-config recorded in the minikube profile"
fi

if [ "$CHANGED" = 1 ]; then
  log "restarting kube-apiserver"
  node 'sudo docker ps -q --filter name=k8s_kube-apiserver | xargs -r sudo docker rm -f >/dev/null' || true
  sleep 8   # the old container must be gone before /readyz can mean the new one
  for i in $(seq 1 60); do
    kubectl get --raw /readyz >/dev/null 2>&1 && break
    sleep 5
  done
  kubectl get --raw /readyz >/dev/null || { echo "API server did not come back" >&2; exit 1; }
  log "API server ready"
fi

if [ "$REWRITE" = 1 ]; then
  log "rewriting every Secret"
  kubectl get secrets -A -o json | kubectl replace -f - > "$W/replace.log" 2> "$W/replace.err" || true
  log "replaced: $(grep -c replaced "$W/replace.log" || true) secrets; errors: $(grep -c . "$W/replace.err" || true)"
  head -3 "$W/replace.err" | sed 's/\(Error from server\).*/\1 (see kubectl for detail)/' >&2 || true
fi

# proof: the stored bytes start with k8s:enc:<provider>:v1:<key name>; nothing else is printed
ETCD_POD="$(kubectl -n kube-system get pods -l component=etcd -o name | head -1)"
PREFIX="$(kubectl -n kube-system exec "$ETCD_POD" -- etcdctl --endpoints=https://127.0.0.1:2379 \
  --cacert=/var/lib/minikube/certs/etcd/ca.crt --cert=/var/lib/minikube/certs/etcd/server.crt \
  --key=/var/lib/minikube/certs/etcd/server.key get /registry/secrets/api-gateway/api-secrets --print-value-only \
  | grep -ao 'k8s:enc:[a-z]*:v1:[A-Za-z0-9]*' | head -1 || true)"
if [ -n "$PREFIX" ]; then log "etcd stores api-gateway/api-secrets as $PREFIX (value not shown)"; else echo "NOT ENCRYPTED: no k8s:enc: prefix" >&2; exit 1; fi
