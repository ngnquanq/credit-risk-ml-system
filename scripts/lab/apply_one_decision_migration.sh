#!/usr/bin/env bash
# Apply migration 007 (one automated decision per application) to a running operational database.
# Idempotent: the SQL uses IF NOT EXISTS, so running it twice changes nothing. Non-destructive.
#
# Direct connection (credentials come from the environment, never from arguments):
#   PGHOST=... PGPORT=5432 PGUSER=... PGPASSWORD=... PGDATABASE=operations scripts/lab/apply_one_decision_migration.sh
# Through kubectl (the pod's own PGUSER and POSTGRES_DB are used, nothing is printed):
#   OPS_DB_POD=ops-postgres-0 OPS_DB_NAMESPACE=data-services scripts/lab/apply_one_decision_migration.sh
set -euo pipefail

SQL="$(cd "$(dirname "$0")/../.." && pwd)/services/loan-api/schema/007_one_automated_decision.sql"
NS="${OPS_DB_NAMESPACE:-data-services}"

if [ -n "${OPS_DB_POD:-}" ]; then
  run() { kubectl exec -i -n "$NS" "$OPS_DB_POD" -- sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At "$@"' sh "$@"; }
else
  command -v psql >/dev/null || { echo "psql not found; set OPS_DB_POD to run through kubectl" >&2; exit 1; }
  run() { psql -v ON_ERROR_STOP=1 -At "$@"; }
fi

state() {
  run -c "select 'column automated_decision: ' || count(*) from information_schema.columns where table_name='application_status_log' and column_name='automated_decision'" \
      -c "select 'index uq_status_log_one_automated_decision: ' || count(*) from pg_indexes where indexname='uq_status_log_one_automated_decision'" \
      -c "select 'status log rows: ' || count(*) from application_status_log" </dev/null
}

echo "before:"; state
run < "$SQL"
echo "after:"; state
echo "migration 007 applied"
