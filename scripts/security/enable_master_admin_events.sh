#!/usr/bin/env bash
# O4: Keycloak master realm (and, for realms imported before the files declared it, customers and staff) admin events on (who changed what in the admin console and API), logged to stdout.
# The master realm is not in platform/foundation/identity/realms (Keycloak creates it), so this is a make step, idempotent:
# `make k8s-keycloak-master-events`. staff and customers declare the same settings in their realm files.
# kcadm logs in with the pod's own bootstrap admin variables; no credential passes through this script.
set -euo pipefail
NS="${KC_NAMESPACE:-identity}"; POD="${KC_POD:-keycloak-0}"
kubectl exec -i -n "$NS" "$POD" -- bash -s <<'KC'
set -e
K=/opt/keycloak/bin/kcadm.sh
$K config credentials --server http://localhost:8080 --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME" --password "$KC_BOOTSTRAP_ADMIN_PASSWORD" >/dev/null 2>&1
for R in master customers staff; do
  $K update realms/$R -s eventsEnabled=true -s adminEventsEnabled=true -s adminEventsDetailsEnabled=true -s 'eventsListeners=["jboss-logging"]'
  echo "realm $R settings now:"
  $K get realms/$R --fields eventsEnabled,adminEventsEnabled,adminEventsDetailsEnabled,eventsListeners
done
KC
