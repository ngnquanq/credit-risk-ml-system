#!/usr/bin/env bash
# Run on the lab host with its mlops kubeconfig. Makes the Keycloak client `superset` in realm `staff` exist in the LIVE
# realm with the secret in $CRS_SUPERSET_STATE/credentials.env (taken from Secret identity/keycloak-clients key
# `superset` when that exists, else generated).
# Realm import (`--import-realm`) only runs for a realm that does not exist yet, so a client added to staff.json later
# needs this step. Idempotent; never prints a secret or a token.
set -euo pipefail
umask 077
export PATH="$HOME/crs-lab-bin:$PATH"
ctx=(--context mlops)
here="$(cd "$(dirname "$0")" && pwd)"
realm_json="$here/../../foundation/identity/realms/staff.json"
env_file="${ADMIN_ENV_FILE:-$HOME/crs-lab.env}"
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT

host="$(kubectl "${ctx[@]}" -n identity get cm public-hosts -o jsonpath='{.data.AUTH_HOST}')"
ip="$(kubectl "${ctx[@]}" -n identity get ingress keycloak -o jsonpath='{.status.loadBalancer.ingress[0].ip}')"
kubectl "${ctx[@]}" -n identity get secret auth-tls -o jsonpath='{.data.ca\.crt}' | base64 -d >"$work/ca.crt"
kc() { curl -fsS --cacert "$work/ca.crt" --resolve "$host:443:$ip" "$@"; }

# Source of truth: Secrets Manager entry crs/identity/keycloak-clients, property `superset` (put_secrets.py from
# SUPERSET_CLIENT_SECRET), synced by External Secrets into Secret identity/keycloak-clients key `superset`. This script
# only copies that value into the mode-600 credentials file Superset starts from and makes the live Keycloak client
# match it; it never generates a secret, so the cluster, Keycloak and Superset cannot drift apart.
state="${CRS_SUPERSET_STATE:-$HOME/crs-logs/superset}"
install -d -m 700 "$state"
touch "$state/credentials.env"
secret="$(kubectl "${ctx[@]}" -n identity get secret keycloak-clients -o jsonpath='{.data.superset}' 2>/dev/null | base64 -d || true)"
[[ -n "$secret" ]] || { echo "Secret identity/keycloak-clients has no superset key: run put_secrets.py (SUPERSET_CLIENT_SECRET) and sync the ExternalSecret" >&2; exit 1; }
grep -v '^CRS_OIDC_CLIENT_SECRET=' "$state/credentials.env" >"$work/creds" || true
printf 'CRS_OIDC_CLIENT_SECRET=%s\n' "$secret" >>"$work/creds"
install -m 600 "$work/creds" "$state/credentials.env"

user="$(grep -E '^(export )?KC_BOOTSTRAP_ADMIN_USERNAME=' "$env_file" | cut -d= -f2- || true)"
pass="$(grep -E '^(export )?(KEYCLOAK_ADMIN_PASSWORD|KC_BOOTSTRAP_ADMIN_PASSWORD)=' "$env_file" | head -1 | cut -d= -f2-)"
jq -n --arg u "${user:-admin}" --arg p "$pass" '"grant_type=password&client_id=admin-cli&username=\($u)&password=\($p|@uri)"' -r >"$work/login"
token="$(kc --data @"$work/login" "https://$host/realms/master/protocol/openid-connect/token" | jq -r .access_token)"
printf 'header = "Authorization: Bearer %s"\n' "$token" >"$work/auth"
api() { kc -K "$work/auth" -H 'Content-Type: application/json' "$@"; }

jq --arg s "$secret" '.clients[] | select(.clientId == "superset") | .secret = $s' "$realm_json" >"$work/client.json"
id="$(api "https://$host/admin/realms/staff/clients?clientId=superset" | jq -r '.[0].id // empty')"
if [[ -z "$id" ]]; then
  api -X POST --data @"$work/client.json" "https://$host/admin/realms/staff/clients" >/dev/null
  echo "superset client created in realm staff"
else
  api -X PUT --data @"$work/client.json" "https://$host/admin/realms/staff/clients/$id" >/dev/null
  echo "superset client updated in realm staff"
fi
