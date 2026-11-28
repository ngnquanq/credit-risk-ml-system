terraform {
  required_version = ">= 1.12.0, < 2.0.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "= 5.100.0"
    }
  }

  # Test: local state (terraform.tfstate in this folder, ignored by git through the repository's tfstate rules).
  # Prod: remote state in S3 with locking; uncomment and fill in, then `terraform init -migrate-state`.
  # backend "s3" {
  #   bucket       = "<state bucket, versioned, SSE-KMS>"
  #   key          = "credit-risk/eks-oss/terraform.tfstate"
  #   region       = "us-east-1"
  #   use_lockfile = true
  #   encrypt      = true
  # }
}
