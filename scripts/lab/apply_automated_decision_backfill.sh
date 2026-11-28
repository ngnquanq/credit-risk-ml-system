#!/usr/bin/env bash
# Apply migration 009 (backfill automated_decision on legacy recorder rows) to a running operational database.
# Idempotent: the SQL only flags applications that have no flagged row yet. Non-destructive.
#
# Direct connection (credentials come from the environment, never from arguments):
#   PGHOST=... PGPORT=5432 PGUSER=... PGPASSWORD=... PGDATABASE=operations scripts/lab/apply_automated_decision_backfill.sh
# Through kubectl (the pod's own PGUSER and POSTGRES_DB are used, nothing is printed):
#   OPS_DB_POD=ops-postgres-0 OPS_DB_NAMESPACE=data-services scripts/lab/apply_automated_decision_backfill.sh
set -euo pipefail

SQL="$(cd "$(dirname "$0")/../.." && pwd)/services/loan-api/schema/009_backfill_automated_decision.sql"
NS="${OPS_DB_NAMESPACE:-data-services}"

if [ -n "${OPS_DB_POD:-}" ]; then
  run() { kubectl exec -i -n "$NS" "$OPS_DB_POD" -- sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At "$@"' sh "$@"; }
else
  command -v psql >/dev/null || { echo "psql not found; set OPS_DB_POD to run through kubectl" >&2; exit 1; }
  run() { psql -v ON_ERROR_STOP=1 -At "$@"; }
fi

state() {
  run -c "select 'flagged automated decisions: ' || count(*) from application_status_log where automated_decision" \
      -c "select 'applications with a recorder decision but no flag: ' || count(distinct sk_id_curr) from application_status_log r where created_by='decision-recorder' and status in ('approved','rejected','manual_review') and not exists (select 1 from application_status_log f where f.sk_id_curr=r.sk_id_curr and f.automated_decision)" </dev/null
}

echo "before:"; state
run < "$SQL"
echo "after:"; state
echo "migration 009 applied"
