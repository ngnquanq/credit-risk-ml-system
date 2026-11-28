# RDS for PostgreSQL 15 for the operational database. Logical replication is on (Debezium reads the WAL through the
# pgoutput plugin); the CDC role gets `GRANT rds_replication` (platform/storage/operational-db/cdc-role-job.yaml,
# CDC_REPLICATION_MODE=rds). The master password is supplied by the caller through a write-only argument, so it never
# reaches the plan or the state.
variable "name" { type = string }
variable "vpc_id" { type = string }
variable "subnet_ids" {
  type        = list(string)
  description = "Private subnets in at least two availability zones"
}
variable "ingress_security_group_ids" {
  type        = list(string)
  description = "Security groups allowed to reach port 5432 (the EKS nodes)"
}
variable "kms_key_arn" {
  type        = string
  description = "CMK for storage, snapshots, Performance Insights and logs"
}
variable "master_password" {
  type        = string
  ephemeral   = true
  sensitive   = true
  description = "Master password; write-only (not stored in plan or state). Changing it needs a new master_password_version."
}
variable "master_password_version" {
  type    = number
  default = 1
}
variable "master_username" {
  type    = string
  default = "ops_admin"
}
variable "db_name" {
  type    = string
  default = "operations"
}
variable "engine_version" {
  type        = string
  default     = "15"
  description = "Major version only: RDS picks the current minor and auto minor upgrades keep it patched (ignored after creation)"
}
variable "instance_class" {
  type    = string
  default = "db.t3.medium"
}
variable "allocated_storage" {
  type    = number
  default = 50
}
variable "max_allocated_storage" {
  type    = number
  default = 200
}
variable "multi_az" {
  type    = bool
  default = true
}
variable "backup_retention_days" {
  type    = number
  default = 14
}
variable "deletion_protection" {
  type    = bool
  default = true
}
variable "skip_final_snapshot" {
  type    = bool
  default = false
}
variable "force_ssl" {
  type        = bool
  default     = true
  description = "rds.force_ssl: refuse connections without TLS"
}
variable "enable_monitoring" {
  type        = bool
  default     = true
  description = "Enhanced Monitoring (needs an IAM role), Performance Insights and CloudWatch Logs exports. Off where the target has none of them (the emulator)."
}

resource "aws_security_group" "this" {
  name        = "${var.name}-rds"
  description = "RDS PostgreSQL ${var.name}: PostgreSQL from the cluster nodes only"
  vpc_id      = var.vpc_id
  tags        = { Name = "${var.name}-rds" }
}

resource "aws_vpc_security_group_ingress_rule" "postgres" {
  count                        = length(var.ingress_security_group_ids)
  security_group_id            = aws_security_group.this.id
  referenced_security_group_id = var.ingress_security_group_ids[count.index]
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  description                  = "PostgreSQL from the cluster nodes"
  # The AWS Emulator reads the referenced group back as "<account>/<sg id>", which Terraform sees as drift on every plan.
  lifecycle {
    ignore_changes = [referenced_security_group_id]
  }
}

resource "aws_db_subnet_group" "this" {
  name       = "${var.name}-rds"
  subnet_ids = var.subnet_ids
}

resource "aws_db_parameter_group" "this" {
  name        = "${var.name}-postgres15"
  family      = "postgres15"
  description = "Logical replication for Debezium, TLS only, connection logging"

  # Static parameter: takes effect at the next reboot (a new instance starts with it).
  parameter {
    name         = "rds.logical_replication"
    value        = "1"
    apply_method = "pending-reboot"
  }
  parameter {
    name         = "rds.force_ssl"
    value        = var.force_ssl ? "1" : "0"
    apply_method = "immediate"
  }
  parameter {
    name         = "log_connections"
    value        = "1"
    apply_method = "immediate"
  }
  parameter {
    name         = "log_disconnections"
    value        = "1"
    apply_method = "immediate"
  }
  lifecycle {
    create_before_destroy = true
  }
}

data "aws_iam_policy_document" "monitoring_assume" {
  count = var.enable_monitoring ? 1 : 0
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["monitoring.rds.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "monitoring" {
  count              = var.enable_monitoring ? 1 : 0
  name               = "${var.name}-rds-monitoring"
  assume_role_policy = data.aws_iam_policy_document.monitoring_assume[0].json
}

resource "aws_iam_role_policy_attachment" "monitoring" {
  count      = var.enable_monitoring ? 1 : 0
  role       = aws_iam_role.monitoring[0].name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonRDSEnhancedMonitoringRole"
}

resource "aws_db_instance" "this" {
  identifier     = "${var.name}-ops"
  engine         = "postgres"
  engine_version = var.engine_version
  instance_class = var.instance_class

  allocated_storage     = var.allocated_storage
  max_allocated_storage = var.max_allocated_storage
  storage_type          = "gp3"
  storage_encrypted     = true
  kms_key_id            = var.kms_key_arn

  db_name                 = var.db_name
  username                = var.master_username
  password_wo             = var.master_password
  password_wo_version     = var.master_password_version
  parameter_group_name    = aws_db_parameter_group.this.name
  db_subnet_group_name    = aws_db_subnet_group.this.name
  vpc_security_group_ids  = [aws_security_group.this.id]
  publicly_accessible     = false
  multi_az                = var.multi_az
  ca_cert_identifier      = "rds-ca-rsa2048-g1"
  network_type            = "IPV4"
  apply_immediately       = false
  backup_retention_period = var.backup_retention_days
  copy_tags_to_snapshot   = true
  deletion_protection     = var.deletion_protection
  skip_final_snapshot     = var.skip_final_snapshot

  final_snapshot_identifier = var.skip_final_snapshot ? null : "${var.name}-ops-final"

  auto_minor_version_upgrade          = true
  iam_database_authentication_enabled = true

  monitoring_interval                   = var.enable_monitoring ? 60 : 0
  monitoring_role_arn                   = var.enable_monitoring ? aws_iam_role.monitoring[0].arn : null
  performance_insights_enabled          = var.enable_monitoring
  performance_insights_kms_key_id       = var.enable_monitoring ? var.kms_key_arn : null
  performance_insights_retention_period = var.enable_monitoring ? 7 : null
  enabled_cloudwatch_logs_exports       = var.enable_monitoring ? ["postgresql", "upgrade"] : []

  lifecycle {
    # Minor upgrades are applied by RDS; the major version stays pinned in var.engine_version.
    ignore_changes = [engine_version]
  }
}

output "address" { value = aws_db_instance.this.address }
output "port" { value = aws_db_instance.this.port }
output "db_name" { value = var.db_name }
output "master_username" { value = var.master_username }
output "security_group_id" { value = aws_security_group.this.id }
output "parameter_group_name" { value = aws_db_parameter_group.this.name }
