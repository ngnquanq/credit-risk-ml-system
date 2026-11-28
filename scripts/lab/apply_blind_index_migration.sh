#!/usr/bin/env bash
# Apply migration 008 (versioned citizen-id blind index, column widened to 80) to a running operational database.
# Idempotent: the SQL checks the column width first, so running it twice changes nothing. Non-destructive.
#
# Direct connection (credentials come from the environment, never from arguments):
#   PGHOST=... PGPORT=5432 PGUSER=... PGPASSWORD=... PGDATABASE=operations scripts/lab/apply_blind_index_migration.sh
# Through kubectl (the pod's own PGUSER and POSTGRES_DB are used, nothing is printed):
#   OPS_DB_POD=ops-postgres-0 OPS_DB_NAMESPACE=data-services scripts/lab/apply_blind_index_migration.sh
set -euo pipefail

SQL="$(cd "$(dirname "$0")/../.." && pwd)/services/loan-api/schema/008_versioned_blind_index.sql"
NS="${OPS_DB_NAMESPACE:-data-services}"

if [ -n "${OPS_DB_POD:-}" ]; then
  run() { kubectl exec -i -n "$NS" "$OPS_DB_POD" -- sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At "$@"' sh "$@"; }
else
  command -v psql >/dev/null || { echo "psql not found; set OPS_DB_POD to run through kubectl" >&2; exit 1; }
  run() { psql -v ON_ERROR_STOP=1 -At "$@"; }
fi

state() {
  run -c "select 'citizen_id_hmac max length: ' || character_maximum_length from information_schema.columns where table_name='applicant_identity' and column_name='citizen_id_hmac'" \
      -c "select 'identities: ' || count(*) from applicant_identity" </dev/null
}

echo "before:"; state
run < "$SQL"
echo "after:"; state
echo "migration 008 applied"
