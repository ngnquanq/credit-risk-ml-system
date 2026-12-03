#!/usr/bin/env bash
# Copy identity/keycloak-admin (username, password) to api-gateway/keycloak-rotation-admin for the signing-key-rotation
# CronJob. Nothing is printed. The copy holds the bootstrap admin: replace it by a dedicated realm-management service
# account before this runs anywhere that matters (documented in docs/security/key-management.md).
set -euo pipefail
kubectl -n identity get secret keycloak-admin -o json | python3 -c '
import json, sys
s = json.load(sys.stdin)
print(json.dumps({"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
                  "metadata": {"name": "keycloak-rotation-admin", "namespace": "api-gateway"},
                  "data": {k: s["data"][k] for k in ("username", "password")}}))
' | kubectl apply -f - >/dev/null
echo "secret api-gateway/keycloak-rotation-admin written"
