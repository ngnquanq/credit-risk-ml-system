#!/usr/bin/env bash
# Apply migrations 012 (reporting views and the read-only crs_superset_reader role), 013 (reason codes in
# decision_reporting_feed) and 014 (channel and application_ref in the feed, reporting.override_log), 015 (no-score reasons count as scoring unavailable), 016 (approve_below and reject_above in the feed, kind in reporting.override_log), 017 (bureau_segment, feature_coverage and missing_groups in the feed) and 018 (one override per application, senior_underwriter in reporting.override_log) to a running operational database. Idempotent and non-destructive.
# If CRS_OPS_PASSWORD is set (or found in $CRS_SUPERSET_STATE/credentials.env) the reader role's password is set
# through stdin; it is never printed and never passed as an argument.
#
# Through kubectl (the pod's own POSTGRES_USER and POSTGRES_DB are used):
#   OPS_DB_POD=ops-postgres-0 OPS_DB_NAMESPACE=data-services scripts/lab/apply_reporting_migrations.sh
# Direct connection (credentials from the environment):
#   PGHOST=... PGPORT=5432 PGUSER=... PGPASSWORD=... PGDATABASE=operations scripts/lab/apply_reporting_migrations.sh
set -euo pipefail
umask 077

SCHEMA="$(cd "$(dirname "$0")/../.." && pwd)/services/loan-api/schema"
NS="${OPS_DB_NAMESPACE:-data-services}"
STATE="${CRS_SUPERSET_STATE:-$HOME/crs-logs/superset}"

if [ -n "${OPS_DB_POD:-}" ]; then
  run() { kubectl exec -i -n "$NS" "$OPS_DB_POD" -- sh -c 'psql -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At "$@"' sh "$@"; }
else
  command -v psql >/dev/null || { echo "psql not found; set OPS_DB_POD to run through kubectl" >&2; exit 1; }
  run() { psql -q -v ON_ERROR_STOP=1 -At "$@"; }
fi

if [ -z "${CRS_OPS_PASSWORD:-}" ] && [ -f "$STATE/credentials.env" ]; then
  CRS_OPS_PASSWORD="$(sed -n 's/^CRS_OPS_PASSWORD=//p' "$STATE/credentials.env" | head -n1)"
fi

# Each migration is skipped when its effect is already there. Re-running an older migration over a newer one is
# not harmless: CREATE OR REPLACE VIEW cannot drop the columns a later migration appended (014 after 016 fails), and
# a same-shape view would silently lose a later fix (012 after 015). No ledger table: a database built from the init
# ConfigMap has every migration applied and no ledger, so the checks look at the schema itself.
feed_has() {  # columns of public.decision_reporting_feed, all present
  local list="" c
  for c in "$@"; do list="$list${list:+, }'$c'"; done
  [ "$(run -c "SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'decision_reporting_feed' AND column_name IN ($list)" </dev/null)" = "$#" ]
}
applied() {
  case "$1" in
    012_*) [ "$(run -c "SELECT count(*) FROM information_schema.views WHERE table_schema = 'reporting' AND table_name = 'decision_outcomes_daily'" </dev/null)" = 1 ] ;;
    013_*) feed_has reason_code_list primary_reason ;;
    014_*) feed_has channel application_ref ;;
    015_*) [ "$(run -c "SELECT to_regclass('reporting.decision_outcomes_daily') IS NOT NULL AND pg_get_viewdef('reporting.decision_outcomes_daily') LIKE '%model_unavailable%'" </dev/null)" = t ] ;;
    016_*) feed_has approve_below reject_above ;;
    017_*) feed_has bureau_segment feature_coverage missing_groups ;;
    018_*) [ "$(run -c "SELECT to_regclass('public.uq_application_status_override') IS NOT NULL" </dev/null)" = t ] ;;
    019_*) [ "$(run -c "SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'applicant_identity' AND column_name = 'erased_at'" </dev/null)" = 1 ] ;;
    *) return 1 ;;
  esac
}

for f in 012_reporting_views.sql 013_decision_reporting_reason_codes.sql 014_reporting_feed_refs.sql 015_reporting_unavailable_reasons.sql 016_review_outcomes.sql 017_file_coverage.sql 018_override_uniqueness.sql 019_applicant_erasure.sql; do
  if applied "$f"; then
    echo "skipped $f: already applied"
    continue
  fi
  run < "$SCHEMA/$f"
  echo "applied $f"
done

if [ -n "${CRS_OPS_PASSWORD:-}" ]; then
  printf "ALTER ROLE crs_superset_reader PASSWORD '%s';\n" "$CRS_OPS_PASSWORD" | run
  echo "crs_superset_reader password set"
else
  echo "CRS_OPS_PASSWORD not set: crs_superset_reader has no password yet" >&2
fi

run -c "select 'reporting views: ' || count(*) from information_schema.views where table_schema = 'reporting'" </dev/null
run -c "select 'reader can read reporting.freshness: ' || has_table_privilege('crs_superset_reader', 'reporting.freshness', 'SELECT')" </dev/null
run -c "select 'reader can read loan_applications: ' || has_table_privilege('crs_superset_reader', 'public.loan_applications', 'SELECT')" </dev/null
