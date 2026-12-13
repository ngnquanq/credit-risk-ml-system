terraform {
  required_version = ">= 1.12.0, < 2.0.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "= 5.100.0"
    }
  }

  # The test root uses local state. scripts/prod-terraform.sh stages this root
  # with a separate S3 backend configured for locking and encryption.
}
