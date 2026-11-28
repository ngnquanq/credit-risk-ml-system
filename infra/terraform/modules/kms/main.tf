variable "name_prefix" { type = string }
variable "dedicated_keys" {
  type        = set(string)
  default     = []
  description = "Optional dedicated keys for managed services: any of rds, msk, elasticache. None by default (target A creates none)."
  validation {
    condition     = length(setsubtract(var.dedicated_keys, ["rds", "msk", "elasticache"])) == 0
    error_message = "dedicated_keys may contain rds, msk and elasticache only."
  }
}

data "aws_caller_identity" "current" {}

# Key policy: the account root (so IAM policies of the IRSA roles decide who uses a key). Nothing is granted to principals outside the account.
data "aws_iam_policy_document" "key" {
  #checkov:skip=CKV_AWS_109:Standard key policy, root of the owning account only; usage is limited by IAM policies of the IRSA roles
  #checkov:skip=CKV_AWS_111:Same: the statement is the account-root delegation to IAM
  #checkov:skip=CKV_AWS_356:Same: a key policy resource is the key itself
  statement {
    sid       = "AccountRoot"
    actions   = ["kms:*"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${data.aws_caller_identity.current.account_id}:root"]
    }
  }
}

locals {
  base_keys = {
    ebs         = "EBS volumes of the data node group"
    eks-secrets = "EKS envelope encryption of Kubernetes Secrets"
    pii-kek     = "Key-encryption key for applicant personal data (APP_PII_KMS_KEYS)"
    s3          = "S3 default encryption of the platform buckets"
    secrets     = "Secrets Manager entries crs/*"
  }
  optional_keys = {
    rds         = "RDS for PostgreSQL storage, snapshots and logs"
    msk         = "MSK broker storage"
    elasticache = "ElastiCache at-rest encryption"
  }
  keys = merge(local.base_keys, { for k, v in local.optional_keys : k => v if contains(var.dedicated_keys, k) })
}

resource "aws_kms_key" "this" {
  for_each                = local.keys
  description             = "${var.name_prefix} ${each.value}"
  enable_key_rotation     = true
  deletion_window_in_days = 7
  policy                  = data.aws_iam_policy_document.key.json
}

resource "aws_kms_alias" "this" {
  for_each      = local.keys
  name          = "alias/${var.name_prefix}-${each.key}"
  target_key_id = aws_kms_key.this[each.key].key_id
}

output "key_arns" { value = { for k, v in aws_kms_key.this : k => v.arn } }
output "key_ids" { value = { for k, v in aws_kms_key.this : k => v.key_id } }
output "aliases" { value = { for k, v in aws_kms_alias.this : k => v.name } }
