variable "region" {
  type    = string
  default = "us-east-1"
}

# Test environment only (AWS Emulator). Empty in prod: real endpoints, real credential validation.
variable "emulator_endpoint" {
  type        = string
  default     = ""
  description = "Base URL of the AWS Emulator, for example https://192.168.49.50:9297. Empty means real AWS."
}
variable "ca_bundle" {
  type        = string
  default     = null
  description = "CA file for the emulator endpoint (or set AWS_CA_BUNDLE)"
}

variable "expected_aws_account" {
  type    = string
  default = null
}

locals {
  emulated = var.emulator_endpoint != ""
}

# Credentials come from the environment (AWS_SHARED_CREDENTIALS_FILE pointing at the emulator's file, or the real
# credential chain). Nothing is stored here.
provider "aws" {
  region                      = var.region
  allowed_account_ids         = var.expected_aws_account == null ? null : [var.expected_aws_account]
  custom_ca_bundle            = var.ca_bundle == "" ? null : var.ca_bundle
  s3_use_path_style           = local.emulated
  skip_credentials_validation = local.emulated
  skip_metadata_api_check     = local.emulated
  skip_requesting_account_id  = local.emulated

  dynamic "endpoints" {
    for_each = local.emulated ? [1] : []
    content {
      s3             = var.emulator_endpoint
      kms            = var.emulator_endpoint
      secretsmanager = var.emulator_endpoint
      iam            = var.emulator_endpoint
      sts            = var.emulator_endpoint
      ec2            = var.emulator_endpoint
      eks            = var.emulator_endpoint
      ecr            = var.emulator_endpoint
      rds            = var.emulator_endpoint
      kafka          = var.emulator_endpoint
      elasticache    = var.emulator_endpoint
    }
  }

  default_tags {
    tags = { project = "credit-risk-ml-system", target = "aws-managed", managed_by = "terraform" }
  }
}
