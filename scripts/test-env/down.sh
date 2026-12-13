#!/usr/bin/env bash
# TEST ONLY. Stop the emulator (its resources and keys vanish with it). Minikube keeps running unless STOP_MINIKUBE=1.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
require_test_env
bash "$ROOT/infra/emulator/run.sh" stop
if [ "${STOP_MINIKUBE:-0}" = 1 ]; then
  minikube stop -p "$MINIKUBE_PROFILE"
else
  echo "Minikube ($MINIKUBE_PROFILE) left running; STOP_MINIKUBE=1 stops it too"
fi
