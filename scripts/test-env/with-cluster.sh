#!/usr/bin/env bash
set -euo pipefail
. "$(dirname "$0")/lib.sh"
require_test_env
target_dirs
trap unpin_test_cluster EXIT
pin_test_cluster
"$@" KUBECONFIG="$KUBECONFIG" K8S_CONTEXT="$K8S_CONTEXT"
