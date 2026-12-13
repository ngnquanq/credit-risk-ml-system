#!/usr/bin/env bash
# TEST ONLY. Bring the test environment (Minikube mlops + AWS Emulator + target) up. Idempotent, safe after a reboot.
# Usage: TARGET=eks-oss|aws-managed up.sh        (ENV is always test; the emulator state lives in memory)
# Env: CONFIRM_KAFKA_SWITCH=1 for aws-managed, PYTHON, TRITON_DEVICE (cpu|gpu), SKIP_ESO=1
set -euo pipefail
. "$(dirname "$0")/lib.sh"
require_test_env
target_dirs
if [ "$TARGET" = aws-managed ] && [ "${CONFIRM_KAFKA_SWITCH:-}" != 1 ]; then
  die "managed startup requires CONFIRM_KAFKA_SWITCH=1" 2
fi
[ "${TEST_ENV_RESET_PII:-0}" != 1 ] ||
  die "PII reset is disabled because stored key aliases cannot verify which applications are stale" 2
EMULATOR_PREPARE="$ROOT/platform/targets/eks-oss/scripts/emulator-prepare.sh"
[ -r "$EMULATOR_PREPARE" ] || die "shared emulator preparation helper is missing: $EMULATOR_PREPARE"
trap unpin_test_cluster EXIT
PYTHON="${PYTHON:-$(command -v python3 || command -v python)}"
TRITON_DEVICE="${TRITON_DEVICE:-cpu}"
cd "$ROOT"
"$PYTHON" -c 'import boto3' 2>/dev/null || die "$PYTHON has no boto3 (put_secrets.py needs it); run with PYTHON=<interpreter with boto3>, e.g. make test-env-up PYTHON=~/crs-train-venv/bin/python"

log "1/8 Minikube ($MINIKUBE_PROFILE)"
if minikube status -p "$MINIKUBE_PROFILE" --format '{{.Host}}/{{.APIServer}}' 2>/dev/null | grep -q '^Running/Running$'; then
  echo "already running"
else
  minikube start -p "$MINIKUBE_PROFILE" --keep-context
fi
pin_test_cluster

log "2/8 AWS Emulator"
# run.sh wants the parent of the per-port state directory (EMULATOR_STATE_DIR here already ends in the port)
EMULATOR_STATE_DIR="$(dirname "$EMULATOR_STATE_DIR")" bash infra/emulator/run.sh start
for _ in $(seq 1 60); do
  [ -s "$EMULATOR_STATE_DIR/ca.pem" ] && [ -s "$EMULATOR_STATE_DIR/emulator_credentials" ] && break
  sleep 2
done
[ -s "$EMULATOR_STATE_DIR/ca.pem" ] || die "emulator state not found in $EMULATOR_STATE_DIR after 120 s"
EMULATOR_STATE_DIR="$(dirname "$EMULATOR_STATE_DIR")" bash infra/emulator/run.sh ca >/dev/null
emulator_env

log "3/8 Terraform (var-file test.tfvars; auto-approve is for this test target only)"
if [ "$TARGET" = aws-managed ]; then
  make -s target-aws-managed-apply ENV=test
else
  ( cd "$TARGET_TF" && terraform init -input=false >/dev/null && terraform apply -input=false -auto-approve -var-file=test.tfvars )
fi

log "4/8 Render the Terraform outputs"
render_extra=()
# aws-managed also renders the object-storage parts (S3) of the eks-oss overlays it reuses; eks-oss alone renders none (MinIO).
[ "$TARGET" = aws-managed ] && render_extra=(--eks-oss-out-dir "$ROOT/platform/targets/eks-oss/rendered")
( cd "$TARGET_TF" && terraform output -json | "$PYTHON" render_outputs.py --env test --out-dir "$TARGET_K8S/rendered" ${render_extra[@]+"${render_extra[@]}"} )

log "5/8 Emulator CA and credentials into the cluster"
EMULATOR_STATE_DIR="$EMULATOR_STATE_DIR" EMULATOR_URL="$EMULATOR_URL" bash "$EMULATOR_PREPARE"

log "6/8 Secrets Manager values from the env files (.env, then the lab env files; values are never printed)"
env_files=()
for f in "$ROOT/.env" "$HOME/crs-lab.env" "$HOME/crs-serving.env"; do [ -f "$f" ] && env_files+=(--env-file "$f"); done
[ "${#env_files[@]}" -gt 0 ] || warn "no .env or ~/crs-lab.env found: secrets from the process environment only"
# Object-storage key pairs: target aws-managed uses the emulator's S3 pair; target eks-oss keeps the MinIO keys from the env files.
s3_creds=()
[ "$TARGET" = aws-managed ] && s3_creds=(--emulator-credentials "$EMULATOR_STATE_DIR/emulator_credentials")
"$PYTHON" "$TARGET_TF/put_secrets.py" --env test ${env_files[@]+"${env_files[@]}"} ${s3_creds[@]+"${s3_creds[@]}"} --apply

log "7/8 Overlay (ENV=test)"
make -s "k8s-target-$TARGET" ENV=test TRITON_DEVICE="$TRITON_DEVICE" SKIP_ESO="${SKIP_ESO:-0}" KUBECONFIG="$KUBECONFIG" K8S_CONTEXT="$K8S_CONTEXT"

log "8/8 Feast registry"
if [ "$TARGET" = eks-oss ]; then
  echo "target eks-oss keeps the Feast registry in MinIO (make k8s-feature-registry); not touched here"
elif aws s3 ls "s3://feast-registry/" 2>/dev/null | grep -q .; then
  echo "registry is not empty, feast apply skipped"
else
  echo "registry is empty: running the feast-apply Job again"
  kubectl -n feature-registry delete job feast-apply --ignore-not-found --wait=true
  kubectl kustomize --load-restrictor LoadRestrictionsNone "$TARGET_K8S/feast/test" | kubectl apply -f -
  kubectl -n feature-registry wait --for=condition=complete job/feast-apply --timeout=300s
fi

log "Readiness"
for d in model-serving/triton model-serving/promoter api-gateway/api-service feature-registry/feast-stream; do
  kubectl -n "${d%%/*}" rollout status "deploy/${d##*/}" --timeout=300s || die "${d} is not ready"
done
bash "$(dirname "$0")/status.sh"
flink_rc=0
"$PYTHON" "$ROOT/scripts/test-env/flink_jobs.py" --target "$TARGET" || flink_rc=$?
if [ "$flink_rc" -eq 2 ]; then
  echo "Flink JobManager is unreachable; check deploy/flink-jobmanager before resubmitting (docs/runbooks/flink-restore.md)." >&2
  exit 3
elif [ "$flink_rc" -ne 0 ]; then
  flink_user_step
  exit 3
fi
log "test-env-up finished (target $TARGET)"
