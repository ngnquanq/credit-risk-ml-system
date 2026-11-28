# Secret containers only. Values are never in Terraform state: infra/terraform/targets/eks-oss/put_secrets.py writes them
# (PutSecretValue) from the environment file. Names match platform/foundation/external-secrets/secret-mappings.
variable "secret_names" {
  type        = list(string)
  description = "Names as <namespace>/<secret>; stored as crs/<namespace>/<secret>"
}
variable "kms_key_arn" {
  type    = string
  default = null
}
variable "recovery_window_in_days" {
  type    = number
  default = 7
}

resource "aws_secretsmanager_secret" "this" {
  #checkov:skip=CKV2_AWS_57:Automatic rotation needs a rotation Lambda per secret (and RotateSecret does not run on the emulator); values are rotated by put_secrets.py (PutSecretValue) and ESO refreshes hourly
  for_each                = toset(var.secret_names)
  name                    = "crs/${each.value}"
  kms_key_id              = var.kms_key_arn
  recovery_window_in_days = var.recovery_window_in_days
}

output "secret_arns" { value = { for k, v in aws_secretsmanager_secret.this : k => v.arn } }
output "secret_names" { value = [for v in aws_secretsmanager_secret.this : v.name] }
