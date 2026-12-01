#!/usr/bin/env bash
# Shared helpers of the test environment scripts (sourced, not run). TEST ONLY: Minikube profile mlops plus the AWS Emulator.
# Nothing here prints a secret value.

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
MINIKUBE_PROFILE="${MINIKUBE_PROFILE:-mlops}"
EMULATOR_STATE_DIR="${EMULATOR_STATE_DIR:-$HOME/crs-logs/p0/emulator-home/9297}"
EMULATOR_URL="${EMULATOR_URL:-https://192.168.49.50:9297}"
FLINK_RESUBMIT_CMD="${FLINK_RESUBMIT_CMD:-bash ~/crs-logs/lt2/flink-resubmit.sh}"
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

# The target must be one that exists in the repo. aws-managed is Target B (P3) and may not be there yet.
target_dirs() {
  TARGET="${TARGET:-eks-oss}"
  case "$TARGET" in
    eks-oss|aws-managed) ;;
    *) die "TARGET must be eks-oss or aws-managed (got: $TARGET)" 2 ;;
  esac
  TARGET_TF="$ROOT/infra/terraform/targets/$TARGET"
  TARGET_K8S="$ROOT/platform/targets/$TARGET"
  if [ ! -d "$TARGET_TF" ] || [ ! -d "$TARGET_K8S" ]; then
    die "target $TARGET is not in this checkout (missing $TARGET_TF or $TARGET_K8S). Only eks-oss exists until phase P3 lands." 2
  fi
  export TARGET TARGET_TF TARGET_K8S
}

# Only the test environment is automated. Anything else is refused before a single command runs.
require_test_env() {
  [ "${ENV:-test}" = test ] || die "the test environment scripts only run with ENV=test (got: ${ENV}); prod is applied by hand, never by these scripts" 2
  ENV=test; export ENV
}

# Number of Flink jobs in state RUNNING; -1 when the job manager cannot be asked.
flink_running_jobs() {
  local out
  out="$(kubectl exec -n data-services deploy/flink-jobmanager -- sh -c \
    'curl -s localhost:8081/jobs/overview 2>/dev/null || python3 -c "import urllib.request;print(urllib.request.urlopen(\"http://localhost:8081/jobs/overview\",timeout=5).read().decode())"' 2>/dev/null)" || { echo -1; return 0; }
  printf '%s' "$out" | python3 -c 'import json,sys
try: print(sum(1 for j in json.load(sys.stdin).get("jobs", []) if j.get("state") == "RUNNING"))
except Exception: print(-1)'
}

flink_user_step() {
  cat >&2 <<MSG
Flink has no running jobs, and this script never submits them (they start from a chosen offset).
Run this yourself on the lab, then re-run the same make target:

    $FLINK_RESUBMIT_CMD

It resubmits both jobs with FLINK_SCAN_STARTUP_MODE=latest-offset, so nothing is replayed.
MSG
}

# SQL on the operational database through the pod's own credentials. Usage: ops_sql "select 1"
ops_sql() {
  kubectl exec -i -n data-services ops-postgres-0 -- sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -c "$1"' sh "$1"
}

# Query the same broker and client security settings used by the deployed feature consumer.
topic_end_offset() {
  kubectl exec -i -n data-services deploy/feature-consumer -- python - "$1" "$TARGET" <<'PYCODE'
import os
import sys

from confluent_kafka import Consumer, TopicPartition
from transport_security.kafka_security import kafka_client_config

topic, target = sys.argv[1:]
bootstrap = os.environ["KAFKA_BOOTSTRAP_SERVERS"]
in_cluster = all(host.strip().startswith("kafka-broker.") for host in bootstrap.split(","))
if in_cluster != (target == "eks-oss"):
    sys.exit("Kafka bootstrap does not match the requested test target")
consumer = Consumer({
    "bootstrap.servers": bootstrap,
    "group.id": "crs-smoke-offset-probe",
    "enable.auto.commit": False,
    **kafka_client_config(),
})
try:
    meta = consumer.list_topics(timeout=10).topics.get(topic)
    if not meta or meta.error or not meta.partitions:
        sys.exit("Required smoke-test topic is unavailable")
    print(sum(consumer.get_watermark_offsets(TopicPartition(topic, part), timeout=10)[1]
              for part in meta.partitions))
finally:
    consumer.close()
PYCODE
}
