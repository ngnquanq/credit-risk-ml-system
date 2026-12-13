#!/usr/bin/env bash
# Apply migration 021 (application_idempotency) to an existing operational database, BEFORE the app-roles job grants on it
# and before rolling loan-api. The migration is idempotent (CREATE ... IF NOT EXISTS). A fresh database already has it.
#   OPS_DB_POD=ops-postgres-0 OPS_DB_NAMESPACE=data-services scripts/lab/apply_idempotency_migration.sh
#   PGHOST=... PGUSER=... PGPASSWORD=... PGDATABASE=operations scripts/lab/apply_idempotency_migration.sh
set -euo pipefail
umask 077
SQL="$(cd "$(dirname "$0")/../.." && pwd)/services/loan-api/schema/021_application_idempotency.sql"
NS="${OPS_DB_NAMESPACE:-data-services}"
if [ -n "${OPS_DB_POD:-}" ]; then
  run() { kubectl exec -i -n "$NS" "$OPS_DB_POD" -- sh -c 'psql -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At "$@"' sh "$@"; }
else
  command -v psql >/dev/null || { echo "psql not found; set OPS_DB_POD to run through kubectl" >&2; exit 1; }
  run() { psql -q -v ON_ERROR_STOP=1 -At "$@"; }
fi
run <"$SQL"
present="$(run -c "SELECT to_regclass('public.application_idempotency') IS NOT NULL")"
[ "$present" = "t" ] || { echo "application_idempotency is still missing after the migration" >&2; exit 1; }
echo "migration 021 applied: application_idempotency exists"
