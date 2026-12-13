#!/usr/bin/env bash
# Run the production Terraform root in an isolated directory with a locked S3 backend.
set -euo pipefail
target="${1:-}"
operation="${2:-}"
case "$target" in eks-oss|aws-managed) ;; *) echo "Unknown Terraform target" >&2; exit 2 ;; esac
case "$operation" in plan|apply|output|verify-backend) ;; *) echo "Expected plan, apply, output or verify-backend" >&2; exit 2 ;; esac
shift 2
[[ "${AWS_PROD_ACCOUNT_ID:-}" =~ ^[0-9]{12}$ ]] ||
  { echo "Set AWS_PROD_ACCOUNT_ID to the expected production account" >&2; exit 2; }
[[ "${TF_PROD_STATE_BUCKET:-}" =~ ^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$ ]] ||
  { echo "Set TF_PROD_STATE_BUCKET to the production Terraform state bucket" >&2; exit 2; }

export AWS_IGNORE_CONFIGURED_ENDPOINT_URLS=true
region="${TF_PROD_STATE_REGION:-${AWS_REGION:-${AWS_DEFAULT_REGION:-us-east-1}}}"
account="$(aws sts get-caller-identity --region "$region" --query Account --output text)"
[ "$account" = "$AWS_PROD_ACCOUNT_ID" ] ||
  { echo "AWS caller identity does not match AWS_PROD_ACCOUNT_ID" >&2; exit 2; }

terraform_root="$(cd "$(dirname "$0")/../infra/terraform" && pwd)"
source_dir="$terraform_root/targets/$target"
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
stage="$scratch/targets/$target"
mkdir -p "$stage"
ln -s "$terraform_root/modules" "$scratch/modules"
cp "$source_dir/"*.tf "$stage/"
for file in .terraform.lock.hcl prod.tfvars AmazonRootCA1.pem; do
  if [ -f "$source_dir/$file" ]; then cp "$source_dir/$file" "$stage/"; fi
done
cat > "$stage/backend_override.tf" <<HCL
terraform {
  backend "s3" {
    encrypt             = true
    use_lockfile        = true
    allowed_account_ids = ["$AWS_PROD_ACCOUNT_ID"]
  }
}
HCL
# Each invocation initializes this backend from scratch and uses its own Terraform data directory.
unset TF_CLI_ARGS TF_CLI_ARGS_init TF_CLI_ARGS_plan TF_CLI_ARGS_apply TF_CLI_ARGS_output TF_WORKSPACE
export TF_DATA_DIR="$scratch/data"
terraform -chdir="$stage" init -input=false -no-color \
  -backend-config="bucket=$TF_PROD_STATE_BUCKET" \
  -backend-config="key=credit-risk/$target/terraform.tfstate" \
  -backend-config="region=$region" >&2

case "$operation" in
  verify-backend) ;;
  output) terraform -chdir="$stage" output -json ;;
  plan|apply)
    terraform -chdir="$stage" "$operation" -var-file=prod.tfvars "$@" -lock=true \
      -var 'emulator_endpoint=' -var 'ca_bundle=' -var "expected_aws_account=$AWS_PROD_ACCOUNT_ID"
    ;;
esac
