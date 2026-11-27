#!/usr/bin/env bash
set -euo pipefail

CH_HOST="${CLICKHOUSE_HOST:?CLICKHOUSE_HOST comes from the shared-endpoints ConfigMap}"

ch() {
  clickhouse-client --host "$CH_HOST" --format TSVRaw --query "$1"
}

tables=(
  "application_dwh:application_train:SK_ID_CURR"
  "application_dwh:application_test:SK_ID_CURR"
  "application_dwh:previous_application:SK_ID_CURR"
  "application_dwh:installments_payments:SK_ID_CURR"
  "application_dwh:pos_cash_balance:SK_ID_CURR"
  "application_dwh:credit_card_balance:SK_ID_CURR"
  "application_external:external_score:SK_ID_CURR"
  "application_external:bureau:SK_ID_CURR"
  "application_external:bureau_balance:SK_ID_BUREAU"
)

for spec in "${tables[@]}"; do
  IFS=: read -r database table sort_key <<< "$spec"
  qualified="${database}.${table}"
  sorted="${database}.${table}__sorted"

  exists=$(ch "SELECT count() FROM system.tables WHERE database='${database}' AND name='${table}'")
  if [[ "$exists" -eq 0 ]]; then
    printf 'table=%s old_key=<missing> new_key=<missing> old_rows=0 new_rows=0 status=missing\n' "$qualified"
    continue
  fi

  old_key=$(ch "SELECT sorting_key FROM system.tables WHERE database='${database}' AND name='${table}'")
  source_rows=$(ch "SELECT count() FROM ${qualified}")
  if [[ -n "$old_key" && "$old_key" != "tuple()" ]]; then
    ch "DROP TABLE IF EXISTS ${sorted}"
    printf 'table=%s old_key=%s new_key=%s old_rows=%s new_rows=%s status=unchanged\n' \
      "$qualified" "$old_key" "$old_key" "$source_rows" "$source_rows"
    continue
  fi

  null_keys=$(ch "SELECT countIf(\`${sort_key}\` IS NULL) FROM ${qualified}")
  if [[ "$null_keys" -ne 0 ]]; then
    printf 'table=%s old_key=%s new_key=%s old_rows=%s new_rows=0 status=null_keys count=%s\n' \
      "$qualified" "${old_key:-<empty>}" "$sort_key" "$source_rows" "$null_keys" >&2
    exit 1
  fi

  ch "DROP TABLE IF EXISTS ${sorted}"
  ch "CREATE TABLE ${sorted} ENGINE = MergeTree() ORDER BY \`${sort_key}\` AS
      SELECT * REPLACE(assumeNotNull(\`${sort_key}\`) AS \`${sort_key}\`)
      FROM ${qualified} WHERE 0"
  ch "INSERT INTO ${sorted}
      SELECT * REPLACE(assumeNotNull(\`${sort_key}\`) AS \`${sort_key}\`)
      FROM ${qualified}"

  sorted_rows=$(ch "SELECT count() FROM ${sorted}")
  if [[ "$source_rows" -ne "$sorted_rows" ]]; then
    printf 'table=%s old_key=%s new_key=%s old_rows=%s new_rows=%s status=count_mismatch\n' \
      "$qualified" "${old_key:-<empty>}" "$sort_key" "$source_rows" "$sorted_rows" >&2
    exit 1
  fi

  ch "EXCHANGE TABLES ${qualified} AND ${sorted}"
  new_key=$(ch "SELECT sorting_key FROM system.tables WHERE database='${database}' AND name='${table}'")
  new_rows=$(ch "SELECT count() FROM ${qualified}")
  if [[ "$new_key" != "$sort_key" || "$new_rows" -ne "$source_rows" ]]; then
    printf 'table=%s old_key=%s new_key=%s old_rows=%s new_rows=%s status=swap_verification_failed\n' \
      "$qualified" "${old_key:-<empty>}" "$new_key" "$source_rows" "$new_rows" >&2
    exit 1
  fi
  printf 'table=%s old_key=%s new_key=%s old_rows=%s new_rows=%s status=migrated\n' \
    "$qualified" "${old_key:-<empty>}" "$new_key" "$source_rows" "$new_rows"
  ch "DROP TABLE ${sorted}"
done

printf '%s\n' 'Raw tables are migrated. Rebuild marts with:'
printf '%s\n' 'kubectl -n data-services delete job dbt-transform-gold --ignore-not-found'
printf '%s\n' 'kubectl apply -k platform/analytics/data-warehouse/dbt'
