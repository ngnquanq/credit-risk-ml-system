#!/usr/bin/env bash
# TEST ONLY. Bring the test environment (Minikube mlops + AWS Emulator + target) up. Idempotent, safe after a reboot.
# Usage: TARGET=eks-oss|aws-managed up.sh        (ENV is always test; the emulator state lives in memory)
# Env:   TEST_ENV_RESET_PII=1   delete test applications whose PII was wrapped by an earlier emulator (key id kms*); without
#                               it only a dry-run listing is printed.
#        PYTHON, TRITON_DEVICE (cpu|gpu, default cpu), SKIP_ESO=1
set -euo pipefail
. "$(dirname "$0")/lib.sh"
require_test_env
target_dirs
PYTHON="${PYTHON:-$(command -v python3 || command -v python)}"
TRITON_DEVICE="${TRITON_DEVICE:-cpu}"
cd "$ROOT"
"$PYTHON" -c 'import boto3' 2>/dev/null || die "$PYTHON has no boto3 (put_secrets.py needs it); run with PYTHON=<interpreter with boto3>, e.g. make test-env-up PYTHON=~/crs-train-venv/bin/python"

log "1/9 Minikube ($MINIKUBE_PROFILE)"
if minikube status -p "$MINIKUBE_PROFILE" --format '{{.Host}}/{{.APIServer}}' 2>/dev/null | grep -q '^Running/Running$'; then
  echo "already running"
else
  minikube start -p "$MINIKUBE_PROFILE"
fi
kubectl cluster-info >/dev/null 2>&1 || die "kubectl cannot reach the cluster after minikube start"

log "2/9 AWS Emulator"
# run.sh wants the parent of the per-port state directory (EMULATOR_STATE_DIR here already ends in the port)
EMULATOR_STATE_DIR="$(dirname "$EMULATOR_STATE_DIR")" bash infra/emulator/run.sh start
for _ in $(seq 1 60); do
  [ -s "$EMULATOR_STATE_DIR/ca.pem" ] && [ -s "$EMULATOR_STATE_DIR/emulator_credentials" ] && break
  sleep 2
done
[ -s "$EMULATOR_STATE_DIR/ca.pem" ] || die "emulator state not found in $EMULATOR_STATE_DIR after 120 s"
EMULATOR_STATE_DIR="$(dirname "$EMULATOR_STATE_DIR")" bash infra/emulator/run.sh ca >/dev/null
emulator_env

log "3/9 Terraform (var-file test.tfvars; auto-approve is for this test target only)"
# FRESH: the emulator holds no resources before this apply (it was restarted, or never had any), whatever the Terraform
# state says. Keying it on the state alone missed the case where the state was removed together with the emulator.
FRESH=0
# KMS keys, not buckets: target eks-oss keeps its objects in MinIO and creates no bucket.
if ! aws kms list-keys --query 'Keys[].KeyId' --output text 2>/dev/null | grep -q .; then
  FRESH=1
fi
( cd "$TARGET_TF" && terraform init -input=false >/dev/null && terraform apply -input=false -auto-approve -var-file=test.tfvars )
if [ "$FRESH" = 1 ]; then
  cat <<MSG
NOTICE: the emulator had no resources, so it was restarted (or is new) since the last run.
        Terraform just created everything, with NEW emulator KMS keys. PII that the API wrapped with the old keys
        (applicant_identity rows with key_id kms*) can no longer be decrypted. That data is disposable test data.
        See the listing below; TEST_ENV_RESET_PII=1 deletes those test applications.
MSG
fi

log "4/9 Render the Terraform outputs"
render_extra=()
# aws-managed also renders the object-storage parts (S3) of the eks-oss overlays it reuses; eks-oss alone renders none (MinIO).
[ "$TARGET" = aws-managed ] && render_extra=(--eks-oss-out-dir "$ROOT/platform/targets/eks-oss/rendered")
( cd "$TARGET_TF" && terraform output -json | "$PYTHON" render_outputs.py --env test --out-dir "$TARGET_K8S/rendered" "${render_extra[@]}" )

log "5/9 Emulator CA and credentials into the cluster"
EMULATOR_STATE_DIR="$EMULATOR_STATE_DIR" EMULATOR_URL="$EMULATOR_URL" bash "$TARGET_K8S/scripts/emulator-prepare.sh"

log "6/9 Secrets Manager values from the env files (.env, then the lab env files; values are never printed)"
env_files=()
for f in "$ROOT/.env" "$HOME/crs-lab.env" "$HOME/crs-serving.env"; do [ -f "$f" ] && env_files+=(--env-file "$f"); done
[ "${#env_files[@]}" -gt 0 ] || warn "no .env or ~/crs-lab.env found: secrets from the process environment only"
# Object-storage key pairs: target aws-managed uses the emulator's S3 pair; target eks-oss keeps the MinIO keys from the env files.
s3_creds=()
[ "$TARGET" = aws-managed ] && s3_creds=(--emulator-credentials "$EMULATOR_STATE_DIR/emulator_credentials")
"$PYTHON" "$TARGET_TF/put_secrets.py" "${env_files[@]}" "${s3_creds[@]}" --apply

log "7/9 Overlay (ENV=test)"
make -s "k8s-target-$TARGET" ENV=test TRITON_DEVICE="$TRITON_DEVICE" ${SKIP_ESO:+SKIP_ESO=1}

log "8/9 Feast registry"
if [ "$TARGET" = eks-oss ]; then
  echo "target eks-oss keeps the Feast registry in MinIO (make k8s-feature-registry); not touched here"
elif aws s3 ls "s3://feast-registry/" 2>/dev/null | grep -q .; then
  echo "registry is not empty, feast apply skipped"
else
  echo "registry is empty: running the feast-apply Job again"
  kubectl -n feature-registry delete job feast-apply --ignore-not-found --wait=true
  kubectl kustomize "$TARGET_K8S/feast/test" | kubectl apply -f -
  kubectl -n feature-registry wait --for=condition=complete job/feast-apply --timeout=300s || warn "feast-apply did not complete in 300 s; check: kubectl -n feature-registry logs job/feast-apply"
fi

log "9/9 PII written under an earlier emulator"
stale_sql="select count(*) from applicant_identity where key_id like 'kms%'"
stale="$(ops_sql "$stale_sql" 2>/dev/null || echo "?")"
echo "applicant_identity rows with a kms* key id: $stale"
if [ "$stale" != 0 ] && [ "$stale" != "?" ]; then
  ops_sql "select left(customer_ref, 12) || '...' as application, created_at from applicant_identity where key_id like 'kms%' order by created_at desc limit 20"
  if [ "${TEST_ENV_RESET_PII:-0}" = 1 ]; then
    if [ "$FRESH" = 1 ]; then
      ops_sql "delete from loan_applications where sk_id_curr in (select customer_ref from applicant_identity where key_id like 'kms%'); delete from applicant_identity where key_id like 'kms%'"
      echo "deleted the test applications above (status rows go with them)"
    else
      echo "TEST_ENV_RESET_PII=1 ignored: the emulator was not restarted, those rows are still readable"
    fi
  elif [ "$FRESH" = 1 ]; then
    echo "dry run: nothing deleted. Re-run with TEST_ENV_RESET_PII=1 to delete exactly those applications."
  else
    echo "the emulator kept its keys, nothing to reset"
  fi
fi

log "Readiness"
for d in model-serving/triton model-serving/promoter api-gateway/api-service feature-registry/feast-stream; do
  kubectl -n "${d%%/*}" rollout status "deploy/${d##*/}" --timeout=300s >/dev/null 2>&1 || warn "${d} is not ready"
done
bash "$(dirname "$0")/status.sh"
jobs="$(flink_running_jobs)"
if [ "$jobs" = 0 ]; then flink_user_step; fi
log "test-env-up finished (target $TARGET)"
