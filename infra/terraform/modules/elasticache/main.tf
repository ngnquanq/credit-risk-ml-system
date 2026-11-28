# ElastiCache for Redis, non-cluster mode (the Feast online store and the readiness coordinator use Lua scripts and
# database numbers 0 and 1, which cluster mode does not allow). TLS in transit and AUTH are on. The auth token is
# generated here (the provider has no write-only form of auth_token, so it is in the state: keep the state encrypted,
# see versions.tf) and written to Secrets Manager for External Secrets.
terraform {
  required_providers {
    random = { source = "hashicorp/random" }
  }
}

variable "name" { type = string }
variable "vpc_id" { type = string }
variable "subnet_ids" { type = list(string) }
variable "ingress_security_group_ids" {
  type        = list(string)
  description = "Security groups allowed to reach port 6379 (the EKS nodes)"
}
variable "kms_key_arn" {
  type        = string
  description = "CMK for data at rest"
}
variable "secrets_kms_key_arn" { type = string }
variable "node_type" {
  type    = string
  default = "cache.t4g.small"
}
variable "num_cache_clusters" {
  type        = number
  default     = 2
  description = "Primary plus replicas; 2 or more turns on automatic failover and Multi-AZ"
}
variable "engine_version" {
  type    = string
  default = "7.1"
}
variable "snapshot_retention_days" {
  type    = number
  default = 7
}
variable "auth_secret_name" {
  type        = string
  default     = "crs/feature-registry/feast-redis-auth"
  description = "Secrets Manager entry read by the ExternalSecret feast-redis-auth (key FEAST_REDIS_PASSWORD)"
}
variable "auth_secret_version" {
  type        = number
  default     = 1
  description = "Bump to write the token again after it was regenerated"
}
variable "secret_recovery_window_days" {
  type        = number
  default     = 7
  description = "0 deletes secrets at once (test: the name can be created again); 7 to 30 in prod"
}
variable "enable_logs" {
  type        = bool
  default     = true
  description = "Slow log to CloudWatch Logs. Off where the target has no logs service (the emulator)."
}

locals {
  ha = var.num_cache_clusters > 1
}

resource "aws_security_group" "this" {
  name        = "${var.name}-redis"
  description = "ElastiCache Redis ${var.name}: Redis from the cluster nodes only"
  vpc_id      = var.vpc_id
  tags        = { Name = "${var.name}-redis" }
}

resource "aws_vpc_security_group_ingress_rule" "redis" {
  count                        = length(var.ingress_security_group_ids)
  security_group_id            = aws_security_group.this.id
  referenced_security_group_id = var.ingress_security_group_ids[count.index]
  ip_protocol                  = "tcp"
  from_port                    = 6379
  to_port                      = 6379
  description                  = "Redis from the cluster nodes"
  # The AWS Emulator reads the referenced group back as "<account>/<sg id>", which Terraform sees as drift on every plan.
  lifecycle {
    ignore_changes = [referenced_security_group_id]
  }
}

resource "aws_elasticache_subnet_group" "this" {
  name       = "${var.name}-redis"
  subnet_ids = var.subnet_ids
}

resource "aws_elasticache_parameter_group" "this" {
  name        = "${var.name}-redis7"
  family      = "redis7"
  description = "Feast online store: never evict features silently"
  parameter {
    name  = "maxmemory-policy"
    value = "noeviction"
  }
}

resource "random_password" "auth" {
  # ElastiCache refuses some characters; Feast splits its connection string on commas and decodes values as JSON, so keep to
  # letters and digits, with at least one letter (an all-digit token would be read as a number).
  length    = 40
  special   = false
  min_upper = 1
  min_lower = 1
}

resource "aws_cloudwatch_log_group" "slow" {
  #checkov:skip=CKV_AWS_158:The slow log holds command names and durations; the log group uses the service-managed key (a CMK needs a key policy for the logs service per region)
  count             = var.enable_logs ? 1 : 0
  name              = "/aws/elasticache/${var.name}/slow-log"
  retention_in_days = 365
}

resource "aws_elasticache_replication_group" "this" {
  replication_group_id = "${var.name}-feast"
  description          = "Feast online store and readiness coordination, non-cluster mode"
  engine               = "redis"
  engine_version       = var.engine_version
  node_type            = var.node_type
  port                 = 6379

  num_cache_clusters         = var.num_cache_clusters
  automatic_failover_enabled = local.ha
  multi_az_enabled           = local.ha

  subnet_group_name    = aws_elasticache_subnet_group.this.name
  security_group_ids   = [aws_security_group.this.id]
  parameter_group_name = aws_elasticache_parameter_group.this.name

  at_rest_encryption_enabled = true
  kms_key_id                 = var.kms_key_arn
  transit_encryption_enabled = true
  auth_token                 = random_password.auth.result

  snapshot_retention_limit   = var.snapshot_retention_days
  auto_minor_version_upgrade = true
  apply_immediately          = false

  dynamic "log_delivery_configuration" {
    for_each = var.enable_logs ? [1] : []
    content {
      destination      = aws_cloudwatch_log_group.slow[0].name
      destination_type = "cloudwatch-logs"
      log_format       = "json"
      log_type         = "slow-log"
    }
  }

  lifecycle {
    # The emulator picks the endpoint port, so the provider reads it back as drift (docs/03-handoff/aws-emulator-compatibility.md).
    ignore_changes = [port]
  }
}

resource "aws_secretsmanager_secret" "auth" {
  #checkov:skip=CKV2_AWS_57:Automatic rotation needs a rotation Lambda; the token is rotated by regenerating it (random_password) and bumping auth_secret_version
  name                    = var.auth_secret_name
  kms_key_id              = var.secrets_kms_key_arn
  recovery_window_in_days = var.secret_recovery_window_days
}

resource "aws_secretsmanager_secret_version" "auth" {
  secret_id                = aws_secretsmanager_secret.auth.id
  secret_string_wo         = jsonencode({ FEAST_REDIS_PASSWORD = random_password.auth.result })
  secret_string_wo_version = var.auth_secret_version
}

output "primary_endpoint" { value = aws_elasticache_replication_group.this.primary_endpoint_address }
output "reader_endpoint" { value = aws_elasticache_replication_group.this.reader_endpoint_address }
output "port" { value = aws_elasticache_replication_group.this.port }
output "security_group_id" { value = aws_security_group.this.id }
output "auth_secret_name" { value = aws_secretsmanager_secret.auth.name }
