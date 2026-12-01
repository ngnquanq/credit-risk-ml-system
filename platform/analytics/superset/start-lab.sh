#!/usr/bin/env bash
# Run on the lab host with its mlops kubeconfig and Docker. The HTTP listener is loopback only.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
state="${CRS_SUPERSET_STATE:-$HOME/crs-logs/superset}"
install -d -m 700 "$state"
if [[ ! -f "$state/credentials.env" ]]; then
  printf 'SUPERSET_SECRET_KEY=%s\nSUPERSET_ADMIN_PASSWORD=%s\nCRS_CLICKHOUSE_PASSWORD=%s\n' \
    "$(openssl rand -hex 48)" "$(openssl rand -hex 24)" "$(openssl rand -hex 24)" >"$state/credentials.env"
fi
if ! grep -q '^CRS_OPS_PASSWORD=' "$state/credentials.env"; then
  printf 'CRS_OPS_PASSWORD=%s\n' "$(openssl rand -hex 24)" >>"$state/credentials.env"
fi
set -a
source "$state/credentials.env"
set +a
export CRS_CLICKHOUSE_URI="clickhousedb://superset_bi:${CRS_CLICKHOUSE_PASSWORD}@127.0.0.1:28123/application_mart"
export CRS_OPS_URI="postgresql+psycopg2://crs_superset_reader:${CRS_OPS_PASSWORD}@127.0.0.1:25432/operations"

{
  cat <<'SQL'
CREATE SCHEMA IF NOT EXISTS reporting;
CREATE OR REPLACE VIEW reporting.submission_daily AS
SELECT (created_at AT TIME ZONE 'UTC')::date AS submission_date,
       count(*) AS submission_count, max(created_at) AS last_submission_at
FROM public.loan_applications
GROUP BY 1;
SELECT 'CREATE ROLE crs_superset_reader LOGIN'
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'crs_superset_reader') \gexec
ALTER ROLE crs_superset_reader SET default_transaction_read_only = on;
GRANT CONNECT ON DATABASE operations TO crs_superset_reader;
GRANT USAGE ON SCHEMA reporting TO crs_superset_reader;
GRANT SELECT ON reporting.submission_daily TO crs_superset_reader;
SQL
  printf "ALTER ROLE crs_superset_reader PASSWORD '%s';\n" "$CRS_OPS_PASSWORD"
} | kubectl --context mlops -n data-services exec -i sts/ops-postgres -- sh -ec \
  'exec psql -q -1 -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'

if ! (echo >/dev/tcp/127.0.0.1/25432) 2>/dev/null; then
  nohup kubectl --context mlops -n data-services port-forward sts/ops-postgres 25432:5432 \
    >"$state/postgres-forward.log" 2>&1 </dev/null &
fi

hash="$(printf '%s' "$CRS_CLICKHOUSE_PASSWORD" | sha256sum | cut -d ' ' -f1)"
xml="<clickhouse><users><superset_bi><password_sha256_hex>$hash</password_sha256_hex><networks><ip>127.0.0.1</ip><ip>::1</ip></networks><grants><query>GRANT SELECT ON application_mart.mart_status_history_daily</query><query>GRANT SELECT ON application_mart.mart_decision_reporting_daily</query></grants></superset_bi></users></clickhouse>"
printf '%s' "$xml" | jq -Rs '{data:{"superset-bi.xml":.}}' |
  kubectl --context mlops -n data-services patch cm clickhouse-extra-users --type=merge --patch-file=/dev/stdin

if ! curl -fsS http://127.0.0.1:28123/ping >/dev/null 2>&1; then
  nohup kubectl --context mlops -n data-services port-forward svc/clickhouse-server 28123:8123 \
    >"$state/clickhouse-forward.log" 2>&1 </dev/null &
fi
ready=false
for _ in {1..45}; do
  if printf 'user = "superset_bi:%s"\n' "$CRS_CLICKHOUSE_PASSWORD" |
    curl -fsS --config - --data-binary 'SELECT count() FROM application_mart.mart_decision_reporting_daily' \
      http://127.0.0.1:28123/ >/dev/null 2>&1; then
    ready=true
    break
  fi
  sleep 2
done
"$ready" || { echo "ClickHouse reporting connection is unavailable" >&2; exit 1; }

image=crs/superset:lab-6.0.0
docker build -t "$image" .
docker volume create crs-superset-home >/dev/null
common=(--network host -v crs-superset-home:/app/superset_home -e SUPERSET_SECRET_KEY
        -e SUPERSET_CONFIG_PATH=/app/pythonpath/superset_config.py)
docker run --rm "${common[@]}" -e SUPERSET_ADMIN_PASSWORD -e CRS_CLICKHOUSE_URI -e CRS_OPS_URI \
  --entrypoint /bin/bash "$image" -ec '
    superset db upgrade
    if ! superset fab list-users | grep -wq crs-bi-admin; then
      superset fab create-admin --username crs-bi-admin --firstname CRS --lastname BI \
        --email crs-bi-admin@example.test --password "$SUPERSET_ADMIN_PASSWORD"
    fi
    superset init
    python /app/crs/provision.py
  '

if ! docker container inspect crs-superset >/dev/null 2>&1; then
  docker run -d --name crs-superset --restart unless-stopped "${common[@]}" \
    --entrypoint /app/.venv/bin/gunicorn "$image" -b 127.0.0.1:18088 -w 2 \
    --timeout 90 'superset.app:create_app()'
else
  docker start crs-superset >/dev/null
fi
