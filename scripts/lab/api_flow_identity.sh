#!/usr/bin/env bash
# LAB ONLY. Prepare a lab cluster so scripts/e2e/api_flow.py can call the Loan API as an applicant.
#   up    the API trusts the internal CA that signed the auth host's certificate and resolves the host, a test applicant,
#         password grant on the portal client, and an access token written to $TOKEN_FILE (mode 600)
#   down  password grant off again, token file removed
# down keeps the API's CA trust and host alias on purpose: the API needs them to fetch the signing keys from the auth host
# for every token, not only for this test, so removing them would break token validation in the lab.
# The certificate is made by cert-manager (Certificate identity/auth-tls, ADR-0022); this script no longer creates keys.
# Needs kubectl, openssl (to decode base64), python3 and these in the environment: APPLICANT_PORTAL_CLIENT_SECRET.
# The applicant's password is generated into ~/crs-lab-user.env the first time. Nothing secret is printed.
set -euo pipefail

AUTH_HOST="${AUTH_HOST:-auth.credit.local}"
# The token goes to a private per-user directory, not a predictable world-visible path.
token_dir="${XDG_RUNTIME_DIR:-$HOME/.cache}/crs"
mkdir -p "$token_dir" && chmod 700 "$token_dir"
TOKEN_FILE="${TOKEN_FILE:-$token_dir/crs-token}"
USER_ENV="${USER_ENV:-$HOME/crs-lab-user.env}"
EMAIL="lab-applicant@example.test"
kc() { kubectl exec -i -n identity keycloak-0 -- env "${@:2}" bash -s <<<"$1"; }
KCADM='K=/opt/keycloak/bin/kcadm.sh; $K config credentials --server http://localhost:8080 --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME" --password "$KC_BOOTSTRAP_ADMIN_PASSWORD" >/dev/null 2>&1;'
client_id='CID=$($K get clients -r customers -q clientId=applicant-portal --fields id --format csv --noquotes);'

up() {
  local jwks_url pod attempt
  : "${APPLICANT_PORTAL_CLIENT_SECRET:?Set the lab applicant portal client secret}"
  umask 077
  [ -f "$USER_ENV" ] || python3 -c "import secrets; print('export LAB_APPLICANT_PASSWORD=' + secrets.token_urlsafe(18))" > "$USER_ENV"
  set -a; . "$USER_ENV"; set +a

  # 1. TLS for the auth host: cert-manager issues Certificate identity/auth-tls from the internal CA (make k8s-certificates,
  #    make k8s-identity); the Ingress already points at Secret auth-tls. The API trusts the CA (ca.crt), not the leaf,
  #    so a renewed leaf needs no change here.
  if ! kubectl wait --for=condition=Ready --timeout=180s certificate/auth-tls -n identity >/dev/null 2>&1; then
    echo "Certificate identity/auth-tls is not Ready. Run: make k8s-identity (it creates the internal CA first)" >&2
    return 1
  fi
  dir="$(mktemp -d)"; trap 'rm -rf "$dir"' RETURN
  kubectl get secret auth-tls -n identity -o jsonpath='{.data.ca\.crt}' | openssl base64 -d -A > "$dir/ca.crt"
  [ -s "$dir/ca.crt" ] || { echo "Secret identity/auth-tls has no ca.crt" >&2; return 1; }
  kubectl create secret generic auth-ca -n api-gateway --from-file=ca.crt="$dir/ca.crt" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
  ip="$(kubectl get svc ingress-nginx-controller -n ingress-nginx -o jsonpath='{.spec.clusterIP}')"
  kubectl patch deployment api-service -n api-gateway --patch "$(cat <<YAML
spec:
  template:
    spec:
      hostAliases: [{ip: "$ip", hostnames: ["$AUTH_HOST"]}]
      volumes: [{name: auth-ca, secret: {secretName: auth-ca}}]
      containers:
        - name: api
          env: [{name: SSL_CERT_FILE, value: /etc/auth-ca/ca.crt}]
          volumeMounts: [{name: auth-ca, mountPath: /etc/auth-ca, readOnly: true}]
YAML
)" >/dev/null
  kubectl rollout status deployment/api-service -n api-gateway --timeout=240s >/dev/null
  # Pod readiness checks /health. Wait for the ingress and each API pod to agree on the new TLS cert too.
  jwks_url="https://$AUTH_HOST/realms/customers/protocol/openid-connect/certs"
  for pod in $(kubectl get pods -n api-gateway -l app=api-service --field-selector=status.phase=Running -o name); do
    for attempt in {1..45}; do
      if kubectl exec -n api-gateway "$pod" -- python -c \
        'import sys, urllib.request; urllib.request.urlopen(sys.argv[1], timeout=4).close()' "$jwks_url" >/dev/null 2>&1; then
        break
      fi
      if [ "$attempt" -eq 45 ]; then
        echo "$pod could not fetch the Keycloak signing keys over TLS" >&2
        return 1
      fi
      sleep 2
    done
  done

  # 2. A test applicant (the realm uses the email as the username) and the password grant on the portal client
  kc "$KCADM"'
    UID_=$($K get users -r customers -q email='"$EMAIL"' --fields id --format csv --noquotes)
    if [ -z "$UID_" ]; then $K create users -r customers -s username='"$EMAIL"' -s email='"$EMAIL"' -s enabled=true -s emailVerified=true -s firstName=Lab -s lastName=Applicant >/dev/null; UID_=$($K get users -r customers -q email='"$EMAIL"' --fields id --format csv --noquotes); fi
    $K set-password -r customers --userid "$UID_" --new-password "$APPLICANT_PW"
    $K add-roles -r customers --uid "$UID_" --rolename applicant
    '"$client_id"' $K update clients/$CID -r customers -s directAccessGrantsEnabled=true' APPLICANT_PW="$LAB_APPLICANT_PASSWORD"

  # 3. Token (through a short-lived port-forward)
  kubectl port-forward -n identity svc/keycloak 18080:8080 >/dev/null 2>&1 & pf=$!; trap 'kill "$pf" 2>/dev/null || true; rm -rf "$dir"' RETURN; sleep 3
  python3 - "$EMAIL" "$TOKEN_FILE" <<'PY'
import json, os, sys, urllib.parse, urllib.request
email, out = sys.argv[1:3]
data = urllib.parse.urlencode({"grant_type": "password", "client_id": "applicant-portal", "client_secret": os.environ["APPLICANT_PORTAL_CLIENT_SECRET"],
                               "username": email, "password": os.environ["LAB_APPLICANT_PASSWORD"]}).encode()
token = json.load(urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:18080/realms/customers/protocol/openid-connect/token", data=data), timeout=20))["access_token"]
open(out, "w").write(token); os.chmod(out, 0o600)
PY
  echo "ready: token in $TOKEN_FILE. Forward the API (service port 80): kubectl port-forward -n api-gateway svc/api-service 18000:80, then run scripts/e2e/api_flow.py with API_URL=http://127.0.0.1:18000 TOKEN=\$(cat $TOKEN_FILE); then: $0 down"
}

down() {
  kc "$KCADM $client_id"' $K update clients/$CID -r customers -s directAccessGrantsEnabled=false'
  rm -f "$TOKEN_FILE"; echo "password grant off, token removed"
}

case "${1:-}" in up) up ;; down) down ;; *) echo "usage: $0 up|down" >&2; exit 2 ;; esac
