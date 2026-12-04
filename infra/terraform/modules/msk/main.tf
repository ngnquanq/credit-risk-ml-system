# Amazon MSK (provisioned) with TLS in transit, SASL/SCRAM-SHA-512 and KMS encryption at rest. Topic auto-creation is
# off: topics are made by the AdminClient job (platform/foundation/integration/message-broker/04-kafka-init.yaml).
#
# SCRAM users: for each user the module generates a password (ephemeral, never in the state) and writes it twice, with
# the same write-only value:
#   AmazonMSK_<name>_<user>   {"username","password"}: the secret MSK reads (name prefix AmazonMSK_ and a CMK are required)
#   crs/<namespace>/<secret>  the Secret External Secrets maps into the cluster (shape per platform secret, see local.shapes)
terraform {
  required_providers {
    random = { source = "hashicorp/random" }
  }
}

variable "name" { type = string }
variable "vpc_id" { type = string }
variable "client_subnet_ids" {
  type        = list(string)
  description = "One subnet per availability zone used; the broker count must be a multiple of the number of subnets (1 broker: 1 subnet)"
}
variable "ingress_security_group_ids" {
  type        = list(string)
  description = "Security groups allowed to reach the SASL/SCRAM port 9096 (the EKS nodes)"
}
variable "kms_key_arn" {
  type        = string
  description = "CMK for the broker volumes"
}
variable "secrets_kms_key_arn" {
  type        = string
  description = "CMK for the secrets (MSK refuses the default aws/secretsmanager key)"
}
variable "kafka_version" {
  type    = string
  default = "3.6.0"
}
variable "broker_count" {
  type        = number
  default     = 3
  description = "3 for prod (replication factor 3, min.insync.replicas 2). 1 on the AWS Emulator, whose multi-broker clusters advertise one address."
}
variable "instance_type" {
  type    = string
  default = "kafka.m5.large"
}
variable "volume_gb" {
  type    = number
  default = 100
}
variable "secret_recovery_window_days" {
  type        = number
  default     = 7
  description = "0 deletes secrets at once (test: the name can be created again); 7 to 30 in prod"
}
variable "enable_logs" {
  type        = bool
  default     = true
  description = "Broker logs to CloudWatch Logs. Off where the target has no logs service (the emulator)."
}
variable "create_configuration" {
  type        = bool
  default     = true
  description = "Cluster configuration resource (auto.create.topics.enable=false and the replication defaults)"
}
variable "scram_users" {
  type = map(object({
    platform_secrets = map(string) # Secrets Manager name (crs/<namespace>/<secret>) -> shape: client or knative
  }))
  description = "SCRAM user name -> the platform secrets that carry the same credentials"
}
variable "credentials_version" {
  type        = number
  default     = 1
  description = "Bump to generate and write new passwords (write-only values are sent only when this changes)"
}
variable "ca_certificate_pem" {
  type        = string
  default     = ""
  description = "CA that signed the broker certificates, for the Knative secret (key ca.crt). MSK uses Amazon Root CA 1."
}

locals {
  replication_factor = min(var.broker_count, 3)
  min_isr            = min(2, local.replication_factor)
  # Flattened: one entry per platform secret.
  platform_secrets = merge([
    for user, cfg in var.scram_users : {
      for secret, shape in cfg.platform_secrets : secret => { user = user, shape = shape }
    }
  ]...)
}

ephemeral "random_password" "scram" {
  for_each = var.scram_users
  length   = 40
  special  = false
}

resource "aws_secretsmanager_secret" "scram" {
  #checkov:skip=CKV2_AWS_57:Automatic rotation needs a rotation Lambda; passwords are rotated by bumping credentials_version (new write-only value, same apply)
  for_each                = var.scram_users
  name                    = "AmazonMSK_${var.name}_${each.key}"
  kms_key_id              = var.secrets_kms_key_arn
  recovery_window_in_days = var.secret_recovery_window_days
}

resource "aws_secretsmanager_secret_version" "scram" {
  for_each                 = var.scram_users
  secret_id                = aws_secretsmanager_secret.scram[each.key].id
  secret_string_wo         = jsonencode({ username = each.key, password = ephemeral.random_password.scram[each.key].result })
  secret_string_wo_version = var.credentials_version
}

resource "aws_secretsmanager_secret" "platform" {
  #checkov:skip=CKV2_AWS_57:Automatic rotation needs a rotation Lambda; passwords are rotated by bumping credentials_version (new write-only value, same apply)
  for_each                = local.platform_secrets
  name                    = each.key
  kms_key_id              = var.secrets_kms_key_arn
  recovery_window_in_days = var.secret_recovery_window_days
}

resource "aws_secretsmanager_secret_version" "platform" {
  for_each  = local.platform_secrets
  secret_id = aws_secretsmanager_secret.platform[each.key].id
  secret_string_wo = jsonencode(
    each.value.shape == "knative" ? {
      protocol         = "SASL_SSL"
      "sasl.mechanism" = "SCRAM-SHA-512"
      user             = each.value.user
      password         = ephemeral.random_password.scram[each.value.user].result
      "ca.crt"         = var.ca_certificate_pem
      } : {
      KAFKA_SASL_USERNAME = each.value.user
      KAFKA_SASL_PASSWORD = ephemeral.random_password.scram[each.value.user].result
    }
  )
  secret_string_wo_version = var.credentials_version
}

resource "aws_security_group" "this" {
  name        = "${var.name}-msk"
  description = "MSK ${var.name}: SASL/SCRAM over TLS from the cluster nodes only"
  vpc_id      = var.vpc_id
  tags        = { Name = "${var.name}-msk" }
}

resource "aws_vpc_security_group_ingress_rule" "scram" {
  count                        = length(var.ingress_security_group_ids)
  security_group_id            = aws_security_group.this.id
  referenced_security_group_id = var.ingress_security_group_ids[count.index]
  ip_protocol                  = "tcp"
  from_port                    = 9096
  to_port                      = 9096
  description                  = "Kafka SASL/SCRAM over TLS from the cluster nodes"
  # The AWS Emulator reads the referenced group back as "<account>/<sg id>", which Terraform sees as drift on every plan.
  lifecycle {
    ignore_changes = [referenced_security_group_id]
  }
}

resource "aws_msk_configuration" "this" {
  count          = var.create_configuration ? 1 : 0
  name           = "${var.name}-kafka"
  kafka_versions = [var.kafka_version]
  server_properties = join("\n", [
    "auto.create.topics.enable=false",
    "default.replication.factor=${local.replication_factor}",
    "min.insync.replicas=${local.min_isr}",
    "num.partitions=4",
    "unclean.leader.election.enable=false",
    "log.retention.hours=168",
    "delete.topic.enable=true",
    "",
  ])
}

resource "aws_cloudwatch_log_group" "broker" {
  #checkov:skip=CKV_AWS_158:Broker logs hold operational messages only; the log group uses the service-managed key (a CMK needs a key policy for the logs service per region)
  count             = var.enable_logs ? 1 : 0
  name              = "/aws/msk/${var.name}/broker"
  retention_in_days = 365
}

resource "aws_msk_cluster" "this" {
  cluster_name           = var.name
  kafka_version          = var.kafka_version
  number_of_broker_nodes = var.broker_count
  enhanced_monitoring    = "PER_BROKER"
  storage_mode           = "LOCAL"

  broker_node_group_info {
    instance_type   = var.instance_type
    client_subnets  = var.client_subnet_ids
    security_groups = [aws_security_group.this.id]
    storage_info {
      ebs_storage_info {
        volume_size = var.volume_gb
      }
    }
  }

  encryption_info {
    encryption_at_rest_kms_key_arn = var.kms_key_arn
    encryption_in_transit {
      client_broker = "TLS"
      in_cluster    = true
    }
  }

  client_authentication {
    unauthenticated = false
    sasl {
      scram = true
    }
  }

  dynamic "configuration_info" {
    for_each = var.create_configuration ? [1] : []
    content {
      arn      = aws_msk_configuration.this[0].arn
      revision = aws_msk_configuration.this[0].latest_revision
    }
  }

  dynamic "logging_info" {
    for_each = var.enable_logs ? [1] : []
    content {
      broker_logs {
        cloudwatch_logs {
          enabled   = true
          log_group = aws_cloudwatch_log_group.broker[0].name
        }
      }
    }
  }

  lifecycle {
    precondition {
      condition     = length(var.client_subnet_ids) > 0 && var.broker_count % length(var.client_subnet_ids) == 0
      error_message = "MSK requires broker_count to be a positive multiple of length(client_subnet_ids)."
    }
  }
}

resource "aws_msk_scram_secret_association" "this" {
  cluster_arn     = aws_msk_cluster.this.arn
  secret_arn_list = [for k, v in aws_secretsmanager_secret.scram : v.arn]
  depends_on      = [aws_secretsmanager_secret_version.scram]
}

output "bootstrap_brokers_sasl_scram" { value = aws_msk_cluster.this.bootstrap_brokers_sasl_scram }
output "cluster_arn" { value = aws_msk_cluster.this.arn }
output "security_group_id" { value = aws_security_group.this.id }
output "scram_secret_names" { value = [for v in aws_secretsmanager_secret.scram : v.name] }
output "platform_secret_names" { value = sort(keys(local.platform_secrets)) }
output "replication_factor" { value = local.replication_factor }
output "min_insync_replicas" { value = local.min_isr }
