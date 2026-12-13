#!/usr/bin/env bash
# Start, stop or inspect the local AWS Emulator container. Idempotent.
# Usage: run.sh start|stop|status|ca
set -euo pipefail

. "$(dirname "${BASH_SOURCE[0]}")/../../scripts/test-env/lab-endpoint.env"

NAME="${EMULATOR_NAME:-crs-aws-emulator}"
IMAGE="${EMULATOR_IMAGE:-crs/aws-emulator:1.0.757}"
NETWORK="${EMULATOR_NETWORK:-mlops}"
IP="${EMULATOR_IP:-$LAB_EMULATOR_IP}"
PORT="${EMULATOR_PORT:-$LAB_EMULATOR_PORT}"
RANGE_END="${EMULATOR_RANGE_END:-9330}"
MEMORY="${EMULATOR_MEMORY:-3g}"
STATE_DIR="${EMULATOR_STATE_DIR:-$HOME/crs-logs/p0/emulator-home}"
CA_OUT="${EMULATOR_CA_OUT:-$HOME/crs-logs/p0/emulator-ca.pem}"

running() { [ "$(docker inspect -f '{{.State.Running}}' "$NAME" 2>/dev/null || echo false)" = true ]; }

start() {
  if running; then echo "already running: $NAME"; return 0; fi
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  mkdir -p "$STATE_DIR"; chmod 700 "$STATE_DIR"
  docker run -d --name "$NAME" --network "$NETWORK" --ip "$IP" \
    --memory "$MEMORY" --memory-swap "$MEMORY" \
    --user "$(id -u):$(id -g)" \
    -e HOME=/home/emulator -v "$STATE_DIR:/home/emulator/.aws/emulator" \
    -e "EMULATOR_BIND_ADDRESS=$IP" \
    -e "EMULATOR_LISTENER_PORT_RANGE=$((PORT + 1))-$RANGE_END" \
    "$IMAGE" -p "$PORT" >/dev/null
  echo "started $NAME at https://$IP:$PORT"
}

stop() { docker rm -f "$NAME" >/dev/null 2>&1 && echo "stopped $NAME" || echo "not present"; }

status() {
  if running; then
    echo "running https://$IP:$PORT"
    docker stats --no-stream --format '{{.MemUsage}} {{.CPUPerc}}' "$NAME"
  else
    echo "not running"
  fi
}

ca() { cp "$STATE_DIR/$PORT/ca.pem" "$CA_OUT" && chmod 600 "$CA_OUT" && echo "$CA_OUT"; }

case "${1:-status}" in
  start) start ;; stop) stop ;; status) status ;; ca) ca ;;
  *) echo "usage: $0 start|stop|status|ca" >&2; exit 2 ;;
esac
