variable "emulator_endpoint" {
  type        = string
  description = "Emulator base URL, for example https://192.168.49.50:9297"
}

variable "ca_bundle" {
  type        = string
  description = "Path to the emulator CA certificate"
}

provider "aws" {
  region = "us-east-1"

  # Credentials come from AWS_SHARED_CREDENTIALS_FILE (the emulator's own file); nothing is stored here.
  custom_ca_bundle            = var.ca_bundle
  s3_use_path_style           = true
  skip_credentials_validation = true
  skip_metadata_api_check     = true
  skip_requesting_account_id  = true

  endpoints {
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
