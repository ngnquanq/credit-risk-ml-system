# One IRSA role per Kubernetes ServiceAccount that talks to AWS. Policies are derived from
# platform/ml/model-serving/provision-buckets.sh (reader and writer per bucket) and the bucket list in the storage module.
variable "name_prefix" { type = string }
variable "oidc_provider_arn" { type = string }
variable "oidc_host" { type = string }
variable "bucket_arns" {
  type        = map(string)
  description = "purpose -> bucket ARN"
}
variable "kms_key_arns" {
  type        = map(string)
  description = "purpose -> KMS key ARN (needs pii-kek, s3, secrets)"
}
variable "secrets_path_arns" {
  type        = list(string)
  default     = []
  description = "ARN patterns of the Secrets Manager entries the external-secrets role reads, e.g. arn:aws:secretsmanager:<region>:<account>:secret:crs/*"
}
variable "secrets_path_arn" {
  type        = string
  default     = null
  description = "Deprecated, use secrets_path_arns. A single pattern; it is added to the list for one release."
}

locals {
  secrets_path_arns = distinct(concat(var.secrets_path_arns, var.secrets_path_arn == null ? [] : [var.secrets_path_arn]))

  # access: read = get and list, rw = read + put and delete (never bucket deletion)
  s3_access = {
    api-service  = { namespace = "api-gateway", sa = "api-service", buckets = { "loan-documents" = "rw" } }
    promoter     = { namespace = "model-serving", sa = "promoter", buckets = { "triton-models" = "rw", "model-bundles" = "rw" } }
    triton       = { namespace = "model-serving", sa = "triton", buckets = { "triton-models" = "read" } }
    scoring      = { namespace = "kserve", sa = "scoring", buckets = { "model-bundles" = "read", "feast-registry" = "read" } }
    monitoring   = { namespace = "kserve", sa = "monitoring", buckets = { "model-bundles" = "read" } }
    feast-apply  = { namespace = "feature-registry", sa = "feast-apply", buckets = { "feast-registry" = "rw" } }
    feast-stream = { namespace = "feature-registry", sa = "feast-stream", buckets = { "feast-registry" = "read" } }
    flink        = { namespace = "data-services", sa = "flink", buckets = { "flink-state" = "rw" } }
    mlflow       = { namespace = "model-registry", sa = "mlflow", buckets = { "mlflow" = "rw" } }
    training     = { namespace = "training-data", sa = "training", buckets = { "training-data" = "rw" } }
    clickhouse   = { namespace = "data-services", sa = "clickhouse", buckets = { "training-data" = "rw" } }
    ops-db       = { namespace = "data-services", sa = "ops-db", buckets = { "pg-backups" = "rw" } }
  }
  s3_actions = {
    read = ["s3:GetObject", "s3:GetObjectVersion"]
    rw   = ["s3:GetObject", "s3:GetObjectVersion", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"]
  }
  all_roles = merge(
    local.s3_access,
    { external-secrets = { namespace = "external-secrets", sa = "external-secrets", buckets = {} } },
  )
  # Only the buckets that exist: target eks-oss has none (MinIO), so only the roles with a KMS or Secrets Manager statement remain.
  role_buckets = { for k, v in local.all_roles : k => { for b, a in v.buckets : b => a if contains(keys(var.bucket_arns), b) } }
  roles        = { for k, v in local.all_roles : k => v if length(local.role_buckets[k]) > 0 || contains(["api-service", "external-secrets"], k) }
}

check "secrets_path_given" {
  assert {
    condition     = length(local.secrets_path_arns) > 0
    error_message = "Set secrets_path_arns (the external-secrets role needs at least one secret path)."
  }
}

data "aws_iam_policy_document" "trust" {
  for_each = local.roles
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [var.oidc_provider_arn]
    }
    condition {
      test     = "StringEquals"
      variable = "${var.oidc_host}:sub"
      values   = ["system:serviceaccount:${each.value.namespace}:${each.value.sa}"]
    }
    condition {
      test     = "StringEquals"
      variable = "${var.oidc_host}:aud"
      values   = ["sts.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "access" {
  for_each = local.roles

  dynamic "statement" {
    for_each = local.role_buckets[each.key]
    content {
      sid       = "Objects${replace(title(replace(statement.key, "-", " ")), " ", "")}"
      actions   = local.s3_actions[statement.value]
      resources = ["${var.bucket_arns[statement.key]}/*"]
    }
  }

  dynamic "statement" {
    for_each = local.role_buckets[each.key]
    content {
      sid       = "List${replace(title(replace(statement.key, "-", " ")), " ", "")}"
      actions   = ["s3:ListBucket", "s3:GetBucketLocation"]
      resources = [var.bucket_arns[statement.key]]
    }
  }

  # Objects are encrypted with the s3 key: readers need Decrypt, writers also GenerateDataKey.
  dynamic "statement" {
    for_each = length(local.role_buckets[each.key]) == 0 ? [] : [1]
    content {
      sid       = "BucketKey"
      actions   = contains(values(local.role_buckets[each.key]), "rw") ? ["kms:Decrypt", "kms:GenerateDataKey"] : ["kms:Decrypt"]
      resources = [var.kms_key_arns["s3"]]
    }
  }

  # Personal data keys: the API wraps and unwraps data keys, only with an encryption context that names a field.
  dynamic "statement" {
    for_each = each.key == "api-service" ? [1] : []
    content {
      sid       = "PiiKek"
      actions   = ["kms:Encrypt", "kms:Decrypt"]
      resources = [var.kms_key_arns["pii-kek"]]
      condition {
        test     = "Null"
        variable = "kms:EncryptionContext:field"
        values   = ["false"]
      }
      condition {
        test     = "ForAllValues:StringEquals"
        variable = "kms:EncryptionContextKeys"
        values   = ["field"]
      }
    }
  }

  dynamic "statement" {
    for_each = each.key == "external-secrets" ? [1] : []
    content {
      sid       = "ReadPlatformSecrets"
      actions   = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
      resources = local.secrets_path_arns
    }
  }

  dynamic "statement" {
    for_each = each.key == "external-secrets" ? [1] : []
    content {
      sid       = "DecryptPlatformSecrets"
      actions   = ["kms:Decrypt"]
      resources = [var.kms_key_arns["secrets"]]
    }
  }
}

resource "aws_iam_role" "this" {
  for_each           = local.roles
  name               = "${var.name_prefix}-${each.key}"
  assume_role_policy = data.aws_iam_policy_document.trust[each.key].json
}

resource "aws_iam_policy" "this" {
  for_each = local.roles
  name     = "${var.name_prefix}-${each.key}"
  policy   = data.aws_iam_policy_document.access[each.key].json
}

resource "aws_iam_role_policy_attachment" "this" {
  for_each   = local.roles
  role       = aws_iam_role.this[each.key].name
  policy_arn = aws_iam_policy.this[each.key].arn
}

output "role_arns" {
  value = { for k, v in aws_iam_role.this : k => v.arn }
}

output "service_accounts" {
  description = "role key -> namespace/serviceaccount, for the kustomize annotation patch"
  value       = { for k, v in local.roles : k => "${v.namespace}/${v.sa}" }
}
