terraform {
  required_version = ">= 1.12.0, < 2.0.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "= 5.100.0"
    }
    # Passwords of the MSK SCRAM users (ephemeral: never in the state) and the ElastiCache auth token.
    random = {
      source  = "hashicorp/random"
      version = "= 3.7.2"
    }
  }

  # Test: local state (terraform.tfstate in this folder, ignored by git through the repository's tfstate rules).
  # Prod: remote state in S3 with locking, encrypted with a CMK; the state holds the ElastiCache auth token, so restrict
  # the bucket and the key to the deployment role. Uncomment and fill in, then `terraform init -migrate-state`.
  # backend "s3" {
  #   bucket       = "<state bucket, versioned, SSE-KMS>"
  #   key          = "credit-risk/aws-managed/terraform.tfstate"
  #   region       = "us-east-1"
  #   use_lockfile = true
  #   encrypt      = true
  # }
}
