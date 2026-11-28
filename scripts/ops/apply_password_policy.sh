#!/usr/bin/env bash
# Bring the password policy of the LIVE Keycloak realms in line with the realm files in git.
# Realm files are imported only when a realm does not exist yet (--import-realm does not overwrite), so a policy change in
# platform/foundation/identity/realms/*.json reaches a running cluster only through this script.
#
#   scripts/ops/apply_password_policy.sh            dry run: print the live and the wanted policy per realm, change nothing
#   scripts/ops/apply_password_policy.sh --apply    update the realms whose policy differs
#
# Needs kubectl, python3, and a running Keycloak (pod identity/keycloak-0) with the blocklist ConfigMap mounted
# (make k8s-identity). The admin credentials are read inside the pod from its own environment (they come from Secret
# keycloak-admin) and are never printed or passed through this shell. Existing passwords stay valid: a policy applies to
# the next password a user sets.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
REALMS="${REALMS:-staff customers}"
NS="${KEYCLOAK_NAMESPACE:-identity}"
POD="${KEYCLOAK_POD:-keycloak-0}"
mode=dry-run
case "${1:-}" in "") ;; --apply) mode=apply ;; *) echo "usage: $0 [--apply]" >&2; exit 2 ;; esac

kcadm() {  # kcadm <script run inside the pod after logging in as the admin>
  kubectl exec -i -n "$NS" "$POD" -- bash -s <<<'K=/opt/keycloak/bin/kcadm.sh
$K config credentials --server http://localhost:8080 --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME" --password "$KC_BOOTSTRAP_ADMIN_PASSWORD" >/dev/null 2>&1 || { echo "admin login failed" >&2; exit 1; }
'"$1"
}

wanted() {  # the policy string in the realm file
  python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["passwordPolicy"])' "$ROOT/platform/foundation/identity/realms/$1.json"
}

status=0
for realm in $REALMS; do
  want="$(wanted "$realm")"
  live="$(kcadm "\$K get realms/$realm --fields passwordPolicy --format csv --noquotes")"
  echo "realm $realm"
  echo "  live:   ${live:-<empty>}"
  echo "  wanted: $want"
  if [ "$live" = "$want" ]; then echo "  same"; continue; fi
  status=1
  if [ "$mode" = apply ]; then
    kcadm "\$K update realms/$realm -s 'passwordPolicy=$want'"
    echo "  updated"
  else
    echo "  differs (dry run; use --apply)"
  fi
done
[ "$mode" = apply ] && status=0
exit "$status"
