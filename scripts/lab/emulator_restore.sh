#!/usr/bin/env bash
# LAB / TEST ONLY. Bring back what target eks-oss uses from the AWS Emulator after the emulator came back empty (lab reboot,
# container restart): a new CA, no KMS keys, no Secrets Manager secrets. Idempotent; prints no secret value.
#
# Steps (each can be repeated safely):
#   1 check   the emulator answers and its state directory has ca.pem and emulator_credentials
#   2 kms+secrets  terraform init + apply -target=module.kms -target=module.secrets (var-file test.tfvars); the target's own state
#             when `terraform init` works, otherwise a scratch state in a mode-700 temporary directory
#   3 render  the Terraform outputs again (new key ids) with render_outputs.py
#   4 put_secrets.py --apply with the env files; NEVER --emulator-credentials (eks-oss keeps objects in MinIO)
#   5 emulator-prepare.sh   new CA and credentials into the cluster ConfigMaps and Secrets
#   6 ESO     force a sync of every ExternalSecret
#   7 restart the Deployments that mount emulator-ca or extra-ca (and the ESO controller, which reads the same CA)
#   8 health  summary of ExternalSecrets, restarted Deployments and PII wrapped by an earlier emulator
#
# Usage: scripts/lab/emulator_restore.sh [--dry-run]     (make lab-emulator-restore, or DRY_RUN=1 make lab-emulator-restore)
# Env:   EMULATOR_STATE_DIR, EMULATOR_URL, PYTHON (needs boto3), TARGET (only eks-oss), SCRATCH_STATE=1 (force a scratch state)
set -euo pipefail
. "$(dirname "$0")/../test-env/lib.sh"

DRY_RUN="${DRY_RUN:-0}"
[ "${1:-}" = "--dry-run" ] && DRY_RUN=1
require_test_env
TARGET=eks-oss
target_dirs
PYTHON="${PYTHON:-$(command -v python3 || command -v python)}"
cd "$ROOT"

run() { if [ "$DRY_RUN" = 1 ]; then printf 'DRY-RUN: %s\n' "$*"; else "$@"; fi; }
step() { printf '%s\n' "-- $*"; }

step "1/8 emulator reachable"
if [ "$DRY_RUN" = 1 ]; then
  echo "DRY-RUN: check $EMULATOR_STATE_DIR/ca.pem and emulator_credentials, then ask $EMULATOR_URL"
else
  [ -s "$EMULATOR_STATE_DIR/ca.pem" ] && [ -s "$EMULATOR_STATE_DIR/emulator_credentials" ] \
    || die "emulator state not found in $EMULATOR_STATE_DIR (start the emulator: infra/emulator/run.sh start)"
  emulator_env
  aws kms list-keys >/dev/null 2>&1 || die "the emulator at $EMULATOR_URL does not answer with the CA in $EMULATOR_STATE_DIR"
  "$PYTHON" -c 'import boto3' 2>/dev/null || die "$PYTHON has no boto3 (put_secrets.py needs it); set PYTHON=<interpreter with boto3>"
fi

step "2/8 Terraform module.kms and module.secrets"
tf_args=(-input=false -auto-approve -var-file=test.tfvars -target=module.kms -target=module.secrets)
if [ "$DRY_RUN" = 1 ]; then
  echo "DRY-RUN: (cd $TARGET_TF && terraform init -input=false && terraform apply ${tf_args[*]})"
  echo "DRY-RUN: fall back to a scratch state when terraform init fails"
else
  if [ "${SCRATCH_STATE:-0}" != 1 ] && ( cd "$TARGET_TF" && terraform init -input=false >/dev/null 2>&1 ); then
    echo "using the target's own Terraform state"
    ( cd "$TARGET_TF" && terraform apply "${tf_args[@]}" )
  else
    echo "terraform init did not work in the target (or SCRATCH_STATE=1): using a scratch state"
    umask 077
    scratch="$(mktemp -d)"; chmod 700 "$scratch"; trap 'rm -rf "$scratch"' EXIT
    ( cd "$TARGET_TF" && TF_DATA_DIR="$scratch/data" terraform init -input=false >/dev/null \
      && TF_DATA_DIR="$scratch/data" terraform apply "${tf_args[@]}" -state="$scratch/terraform.tfstate" )
  fi
fi

step "3/8 render the Terraform outputs (new key ids)"
if [ "$DRY_RUN" = 1 ]; then
  echo "DRY-RUN: (cd $TARGET_TF && terraform output -json | $PYTHON render_outputs.py --env test --out-dir $TARGET_K8S/rendered)"
elif ( cd "$TARGET_TF" && terraform output -json | "$PYTHON" render_outputs.py --env test --out-dir "$TARGET_K8S/rendered" ) >/dev/null 2>&1; then
  echo "rendered"
else
  warn "outputs not rendered (scratch state or targeted apply); run: make target-eks-oss-render ENV=test"
fi

step "4/8 Secrets Manager values (put_secrets.py with the MinIO keys of the env files: eks-oss objects live in MinIO)"
env_files=()
for f in "$ROOT/.env" "$HOME/crs-lab.env" "$HOME/crs-serving.env"; do
  if [ -f "$f" ] || [ "$DRY_RUN" = 1 ]; then env_files+=(--env-file "$f"); fi
done
run "$PYTHON" "$TARGET_TF/put_secrets.py" "${env_files[@]}" --apply

step "5/8 emulator CA and credentials into the cluster"
run env EMULATOR_STATE_DIR="$EMULATOR_STATE_DIR" EMULATOR_URL="$EMULATOR_URL" bash "$TARGET_K8S/scripts/emulator-prepare.sh"

step "6/8 force a sync of every ExternalSecret"
if [ "$DRY_RUN" = 1 ]; then
  echo "DRY-RUN: kubectl annotate externalsecret --all -A force-sync=<epoch> --overwrite"
else
  kubectl annotate externalsecret --all -A "force-sync=$(date +%s)" --overwrite >/dev/null || warn "no ExternalSecret was annotated"
  sleep 15
fi

step "7/8 restart the Deployments that mount emulator-ca or extra-ca"
restart_list() {
  kubectl get deploy -A -o json | "$PYTHON" -c '
import json, sys
mounts = {"emulator-ca", "extra-ca"}
for d in json.load(sys.stdin)["items"]:
    spec = d["spec"]["template"]["spec"]
    names = {v.get("configMap", {}).get("name") for v in spec.get("volumes", [])}
    for c in spec.get("containers", []) + spec.get("initContainers", []):
        for e in c.get("env", []):
            names.add(e.get("valueFrom", {}).get("configMapKeyRef", {}).get("name"))
        for e in c.get("envFrom", []):
            names.add(e.get("configMapRef", {}).get("name"))
    if names & mounts:
        print(d["metadata"]["namespace"] + " " + d["metadata"]["name"])
'
}
if [ "$DRY_RUN" = 1 ]; then
  echo "DRY-RUN: kubectl rollout restart deploy/<each Deployment that mounts emulator-ca or extra-ca> and external-secrets/external-secrets"
else
  { restart_list; echo "external-secrets external-secrets"; } | sort -u | while read -r ns name; do
    kubectl -n "$ns" rollout restart "deploy/$name" >/dev/null && echo "restarted $ns/$name"
  done
  { restart_list; echo "external-secrets external-secrets"; } | sort -u | while read -r ns name; do
    kubectl -n "$ns" rollout status "deploy/$name" --timeout=300s >/dev/null 2>&1 || warn "$ns/$name is not ready"
  done
fi

step "8/8 health summary"
if [ "$DRY_RUN" = 1 ]; then
  echo "DRY-RUN: ExternalSecrets Ready count, status.sh table, PII under an earlier emulator"
else
  total="$(kubectl get externalsecret -A --no-headers 2>/dev/null | wc -l | tr -d ' ')"
  ready="$(kubectl get externalsecret -A --no-headers 2>/dev/null | grep -c 'True' || true)"
  echo "ExternalSecrets ready: $ready of $total"
  [ "$ready" = "$total" ] || warn "some ExternalSecrets are not Ready: kubectl get externalsecret -A"
  aws kms list-keys --query 'length(Keys)' --output text 2>/dev/null | sed 's/^/KMS keys in the emulator: /' || true
  bash "$ROOT/scripts/test-env/status.sh"
  echo "PII wrapped by the old emulator keys (key id kms*) cannot be read; see docs/03-handoff/test-env-runbook.md (the startup refuses to delete them automatically)"
fi
echo "emulator restore finished"
