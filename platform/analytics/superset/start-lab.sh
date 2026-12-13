#!/usr/bin/env bash
# Run on the lab host with its mlops kubeconfig and Docker. The HTTP listener is loopback only.
# usage: start-lab.sh [--break-glass | --provision-only]  (--provision-only rebuilds the image and re-runs the
# idempotent provisioning with the database URIs, then leaves the running container alone)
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

# Reporting views, the read-only reader role and its grants are owned by migrations 012 and 013.
OPS_DB_POD="${OPS_DB_POD:-ops-postgres-0}" CRS_OPS_PASSWORD="$CRS_OPS_PASSWORD" CRS_SUPERSET_STATE="$state" \
  bash ../../../scripts/lab/apply_reporting_migrations.sh >/dev/null

if ! (echo >/dev/tcp/127.0.0.1/25432) 2>/dev/null; then
  nohup kubectl --context mlops -n data-services port-forward sts/ops-postgres 25432:5432 \
    >"$state/postgres-forward.log" 2>&1 </dev/null &
fi

hash="$(printf '%s' "$CRS_CLICKHOUSE_PASSWORD" | sha256sum | cut -d ' ' -f1)"
grants=""
granted=()
for t in mart_status_history_daily mart_review_outcomes_daily mart_challenger_swap_daily mart_challenger_agreement_daily mart_decision_reporting_daily mart_decision_mix_daily mart_final_score_daily \
         mart_override_matrix_daily mart_reason_codes_daily; do
  grants+="<query>GRANT SELECT ON application_mart.$t</query>"
  granted+=("application_mart.$t")
done
for t in model_stability_bins_daily model_monitoring_summary_daily model_feature_stability_daily model_dev_gains \
         model_dev_summary model_versions reporting_thresholds sign_offs model_role_assignments model_score_bin_edges \
         policy_versions policy_strategy_curve policy_recommendation; do
  grants+="<query>GRANT SELECT ON model_monitoring.$t</query>"
  granted+=("model_monitoring.$t")
done
xml="<clickhouse><users><superset_bi><password_sha256_hex>$hash</password_sha256_hex><networks><ip>127.0.0.1</ip><ip>::1</ip></networks><grants>$grants</grants></superset_bi></users></clickhouse>"
printf '%s' "$xml" | jq -Rs '{data:{"superset-bi.xml":.}}' |
  kubectl --context mlops -n data-services patch cm clickhouse-extra-users --type=merge --patch-file=/dev/stdin

if ! curl -fsS http://127.0.0.1:28123/ping >/dev/null 2>&1; then
  nohup kubectl --context mlops -n data-services port-forward svc/clickhouse-server 28123:8123 \
    >"$state/clickhouse-forward.log" 2>&1 </dev/null &
fi
# Ready when superset_bi holds every grant above: the ConfigMap reaches the pod about a minute after the patch, and
# provisioning before that skips the datasets whose grant is new.
ready=false
for _ in {1..60}; do
  have="$(printf 'user = "superset_bi:%s"\n' "$CRS_CLICKHOUSE_PASSWORD" |
    curl -fsS --config - --data-binary 'SHOW GRANTS' http://127.0.0.1:28123/ 2>/dev/null || true)"
  missing=0
  for t in "${granted[@]}"; do grep -Fq "ON $t " <<<"$have " || missing=$((missing + 1)); done
  if [[ -n "$have" && "$missing" -eq 0 ]]; then
    ready=true
    break
  fi
  sleep 3
done
"$ready" || { echo "ClickHouse reporting connection is unavailable" >&2; exit 1; }

# Keycloak SSO: the client secret comes from the cluster secret that `make bi-identity-secret` writes; it is never printed.
# Without CRS_OIDC_ISSUER (for example https://auth.example/realms/staff) or with --break-glass the container runs the
# local login form for the Admin account only.
# The issuer defaults to the realm "staff" behind the public host of the identity namespace (the Ingress hostname Keycloak
# announces); the container maps that name to the Ingress address and trusts the cluster CA, so the back channel needs
# no sudo, no /etc/hosts edit and no TLS bypass. A browser on the lab host needs the same mapping (see README).
if [[ -z "${CRS_OIDC_ISSUER:-}" && "${1:-}" != "--break-glass" ]]; then
  auth_host="$(kubectl --context mlops -n identity get cm public-hosts -o jsonpath='{.data.AUTH_HOST}' 2>/dev/null || true)"
  [[ -z "$auth_host" ]] || export CRS_OIDC_ISSUER="https://$auth_host/realms/staff"
fi
mode=sso
if [[ "${1:-}" == "--break-glass" || -z "${CRS_OIDC_ISSUER:-}" ]] ||
   { [[ "${1:-}" == "--provision-only" ]] && ! grep -q '^CRS_OIDC_CLIENT_SECRET=' "$state/credentials.env"; }; then
  mode=break-glass
elif [[ "${1:-}" != "--provision-only" ]]; then
  # Stores the secret in credentials.env (from keycloak-clients when it has one, else generated) and makes the live
  # Keycloak client match it.
  CRS_SUPERSET_STATE="$state" bash ./ensure-sso-client.sh
fi
set -a
source "$state/credentials.env"
set +a
export CRS_AUTH_MODE="$mode"
sso_args=()
if [[ "$mode" == sso ]]; then
  auth_host="${CRS_OIDC_ISSUER#https://}"; auth_host="${auth_host%%/*}"
  ingress_ip="$(kubectl --context mlops -n identity get ingress keycloak -o jsonpath='{.status.loadBalancer.ingress[0].ip}')"
  kubectl --context mlops -n identity get secret auth-tls -o jsonpath='{.data.ca\.crt}' | base64 -d >"$state/keycloak-ca.crt"
  [[ -s "$state/keycloak-ca.crt" && -n "$ingress_ip" ]] || { echo "Keycloak ingress address or CA is missing" >&2; exit 1; }
  sso_args=(--add-host "$auth_host:$ingress_ip" -v "$state/keycloak-ca.crt:/app/keycloak-ca.crt:ro"
            -e REQUESTS_CA_BUNDLE=/app/keycloak-ca.crt -e SSL_CERT_FILE=/app/keycloak-ca.crt)
fi

image=crs/superset:lab-6.0.0
docker build -t "$image" .
docker volume create crs-superset-home >/dev/null
common=(--network host -v crs-superset-home:/app/superset_home -e SUPERSET_SECRET_KEY -e CRS_AUTH_MODE
        -e CRS_OIDC_ISSUER -e CRS_OIDC_CLIENT_ID -e CRS_OIDC_CLIENT_SECRET -e CRS_REQUIRED_ACR -e CRS_SECURE_COOKIES
        -e SUPERSET_CONFIG_PATH=/app/pythonpath/superset_config.py)
# Provisioning always runs with the local auth class so it needs no Keycloak.
docker run --rm "${common[@]}" -e CRS_AUTH_MODE=break-glass -e SUPERSET_ADMIN_PASSWORD -e CRS_CLICKHOUSE_URI -e CRS_OPS_URI -e REPORTING_ENVIRONMENT \
  --entrypoint /bin/bash "$image" -ec '
    superset db upgrade
    if ! superset fab list-users | grep -wq crs-bi-admin; then
      superset fab create-admin --username crs-bi-admin --firstname CRS --lastname BI \
        --email crs-bi-admin@example.test --password "$SUPERSET_ADMIN_PASSWORD"
    fi
    superset init
    python /app/crs/provision.py
  '

if [[ "${1:-}" == "--provision-only" ]]; then
  echo "Provisioned; the running Superset was not restarted"
  exit 0
fi

docker rm -f crs-superset >/dev/null 2>&1 || true   # settings (auth mode, image) are baked at start
docker run -d --name crs-superset --restart unless-stopped "${common[@]}" "${sso_args[@]}" \
  --health-cmd "curl -fsS http://127.0.0.1:18088/health" \
  --entrypoint /app/.venv/bin/gunicorn "$image" -b 127.0.0.1:18088 -w 2 \
  --timeout 90 'superset.app:create_app()'
echo "Superset is up on 127.0.0.1:18088 (auth: $mode)"
