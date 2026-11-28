variable "name_prefix" {
  type        = string
  description = "Bucket name prefix; bucket names are <prefix>-<purpose> except where a service expects a fixed name"
}
variable "kms_key_arn" { type = string }
variable "buckets" {
  type = map(object({
    expire_noncurrent_days = optional(number)
    expire_days            = optional(number)
  }))
}
variable "fixed_names" {
  type        = bool
  default     = false
  description = "Use the bare purpose as bucket name (the manifests ask for loan-documents, triton-models, ...). Test env: true. Prod needs globally unique names: false."
}

locals {
  names = { for k, _ in var.buckets : k => var.fixed_names ? k : "${var.name_prefix}-${k}" }
}

resource "aws_s3_bucket" "this" {
  #checkov:skip=CKV_AWS_21:Versioning is enabled by aws_s3_bucket_versioning.this (same for_each); the scanner cannot follow the for_each reference
  #checkov:skip=CKV_AWS_145:Default SSE-KMS is set by aws_s3_bucket_server_side_encryption_configuration.this
  #checkov:skip=CKV2_AWS_6:Public access is blocked by aws_s3_bucket_public_access_block.this
  #checkov:skip=CKV2_AWS_61:Lifecycle rules are set by aws_s3_bucket_lifecycle_configuration.this for the buckets that need retention
  #checkov:skip=CKV_AWS_18:Access logging needs a log bucket and is out of scope for the project; CloudTrail data events are the production control
  #checkov:skip=CKV_AWS_144:Cross-region replication doubles storage cost; recovery is by versioning and pg-backups, single-region by design (ADR in docs)
  #checkov:skip=CKV2_AWS_62:No consumer of S3 event notifications in this platform
  for_each = var.buckets
  bucket   = local.names[each.key]
}

resource "aws_s3_bucket_versioning" "this" {
  for_each = aws_s3_bucket.this
  bucket   = each.value.id
  versioning_configuration { status = "Enabled" }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "this" {
  for_each = aws_s3_bucket.this
  bucket   = each.value.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = var.kms_key_arn
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_public_access_block" "this" {
  for_each                = aws_s3_bucket.this
  bucket                  = each.value.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "this" {
  for_each = { for k, v in var.buckets : k => v if v.expire_days != null || v.expire_noncurrent_days != null }
  bucket   = aws_s3_bucket.this[each.key].id
  rule {
    id     = "retention"
    status = "Enabled"
    filter {}
    dynamic "expiration" {
      for_each = each.value.expire_days == null ? [] : [each.value.expire_days]
      content { days = expiration.value }
    }
    dynamic "noncurrent_version_expiration" {
      for_each = each.value.expire_noncurrent_days == null ? [] : [each.value.expire_noncurrent_days]
      content { noncurrent_days = noncurrent_version_expiration.value }
    }
    abort_incomplete_multipart_upload { days_after_initiation = 7 }
  }
  depends_on = [aws_s3_bucket_versioning.this]
}

output "bucket_names" { value = local.names }
output "bucket_arns" { value = { for k, v in aws_s3_bucket.this : k => v.arn } }
