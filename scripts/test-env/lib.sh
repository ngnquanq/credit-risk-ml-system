#!/usr/bin/env bash
# Shared helpers of the test environment scripts (sourced, not run). TEST ONLY: Minikube profile mlops plus the AWS Emulator.
# Nothing here prints a secret value.

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
. "$ROOT/scripts/test-env/lab-endpoint.env"
MINIKUBE_PROFILE="${MINIKUBE_PROFILE:-mlops}"
EMULATOR_STATE_DIR="${EMULATOR_STATE_DIR:-$HOME/crs-logs/p0/emulator-home/$LAB_EMULATOR_PORT}"
EMULATOR_URL="${EMULATOR_URL:-https://$LAB_EMULATOR_IP:$LAB_EMULATOR_PORT}"

export ROOT MINIKUBE_PROFILE EMULATOR_STATE_DIR EMULATOR_URL

log()  { printf '%s\n' "-- $*"; }
warn() { printf '%s\n' "WARN: $*" >&2; }
die()  { printf '%s\n' "ERROR: $*" >&2; exit "${2:-1}"; }

# Client environment of the emulator for aws-cli, boto3 and terraform (test target only).
emulator_env() {
  export AWS_ENDPOINT_URL="$EMULATOR_URL"
  export AWS_CA_BUNDLE="$EMULATOR_STATE_DIR/ca.pem"
  export AWS_SHARED_CREDENTIALS_FILE="$EMULATOR_STATE_DIR/emulator_credentials"
  export AWS_DEFAULT_REGION="${AWS_DEFAULT_REGION:-us-east-1}"
}

# Resolve the selected target in this checkout.
target_dirs() {
  TARGET="${TARGET:-eks-oss}"
  case "$TARGET" in
    eks-oss|aws-managed) ;;
    *) die "TARGET must be eks-oss or aws-managed (got: $TARGET)" 2 ;;
  esac
  TARGET_TF="$ROOT/infra/terraform/targets/$TARGET"
  TARGET_K8S="$ROOT/platform/targets/$TARGET"
  if [ ! -d "$TARGET_TF" ] || [ ! -d "$TARGET_K8S" ]; then
    die "target $TARGET is not in this checkout (missing $TARGET_TF or $TARGET_K8S)." 2
  fi
  export TARGET TARGET_TF TARGET_K8S
}

# Only the test environment is automated. Anything else is refused before a single command runs.
require_test_env() {
  [ "${ENV:-test}" = test ] || die "the test environment scripts only run with ENV=test (got: ${ENV}); prod is applied by hand, never by these scripts" 2
  ENV=test; export ENV
}

# Minikube owns a context named after its profile. Check its configured server against
# the endpoint resolved by Minikube's driver, without altering the user's kubeconfig.
pin_test_cluster() {
  local configured resolved cluster tls_override
  TEST_KUBECONFIG_DIR="$(mktemp -d)" || die "cannot create a temporary kubeconfig directory"
  kubectl --context="$MINIKUBE_PROFILE" config view --minify --flatten --raw > "$TEST_KUBECONFIG_DIR/config" ||
    die "cannot resolve the kubeconfig context for Minikube profile $MINIKUBE_PROFILE"
  export KUBECONFIG="$TEST_KUBECONFIG_DIR/config"
  configured="$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')" ||
    die "cannot read the Minikube context server"
  tls_override="$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.insecure-skip-tls-verify}{.clusters[0].cluster.proxy-url}{.clusters[0].cluster.tls-server-name}')" ||
    die "cannot read the Minikube TLS settings"
  [ -z "$tls_override" ] || die "unexpected TLS or proxy override in the Minikube context"
  cluster="$(kubectl config view --minify -o jsonpath='{.clusters[0].name}')" ||
    die "cannot read the Minikube cluster name"
  [ -n "$cluster" ] || die "Minikube context has no cluster"
  # Force update-context to resolve the driver endpoint independently of the saved URL.
  kubectl config set-cluster "$cluster" --server=https://invalid.invalid >/dev/null ||
    die "cannot prepare the temporary kubeconfig for verification"
  minikube -p "$MINIKUBE_PROFILE" update-context >/dev/null ||
    die "cannot resolve the API server for Minikube profile $MINIKUBE_PROFILE"
  resolved="$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')" ||
    die "cannot read the resolved Minikube API server"
  [[ "$configured" = https://* && "$configured" = "$resolved" ]] ||
    die "kubeconfig server does not match Minikube profile $MINIKUBE_PROFILE"
  [ "$(kubectl config current-context)" = "$MINIKUBE_PROFILE" ] ||
    die "kubeconfig context does not match Minikube profile $MINIKUBE_PROFILE"
  export K8S_CONTEXT="$MINIKUBE_PROFILE"
  kubectl --request-timeout=10s get --raw=/readyz >/dev/null ||
    die "the pinned Minikube API server is unavailable"
}

unpin_test_cluster() {
  if [ -n "${TEST_KUBECONFIG_DIR:-}" ]; then
    rm -f "$TEST_KUBECONFIG_DIR/config"
    rmdir "$TEST_KUBECONFIG_DIR"
  fi
}

flink_user_step() {
  cat >&2 <<MSG
Both Flink jobs must be running. From the repository, recover them with:

    make test-env-flink-recover TARGET=$TARGET MINIKUBE_PROFILE=$MINIKUBE_PROFILE

See docs/03-handoff/test-env-runbook.md for checkpoint and offset selection.
MSG
}

# SQL on the operational database through the pod's own credentials. Usage: ops_sql "select 1"
ops_sql() {
  kubectl exec -i -n data-services ops-postgres-0 -- sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -c "$1"' sh "$1"
}

# Query the same broker and client security settings used by the deployed feature consumer.
topic_probe() {
  kubectl exec -i -n data-services deploy/feature-consumer -- python - "$TARGET" "$@" < "$ROOT/scripts/test-env/broker_probe.py"
}

topic_end_offset() {
  topic_probe sum "$1"
}
