#!/usr/bin/env bash
# Wait for the configured Debezium connector and every task to be RUNNING.
set -euo pipefail
connector="$(kubectl -n data-services get configmap cdc-config -o jsonpath='{.data.CDC_CONNECTOR_NAME}')"
test -n "$connector"
path="/api/v1/namespaces/data-services/services/http:debezium-connect:8083/proxy/connectors/$connector/status"
for _ in $(seq 1 24); do
  if status="$(kubectl --request-timeout=5s get --raw "$path" 2>/dev/null)" &&
     printf '%s' "$status" | "${PYTHON:-python3}" -c '
import json
import sys
status = json.load(sys.stdin)
tasks = status.get("tasks", [])
sys.exit(not (status["connector"]["state"] == "RUNNING" and tasks
              and all(task["state"] == "RUNNING" for task in tasks)))
' 2>/dev/null; then
    printf '%s\n' "Connector $connector and all tasks are RUNNING."
    exit 0
  fi
  sleep 5
done
printf '%s\n' "Connector $connector did not reach RUNNING with all tasks." >&2
exit 1
