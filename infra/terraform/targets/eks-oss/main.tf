variable "name" {
  type    = string
  default = "crs-eks-oss"
}
variable "azs" {
  type    = list(string)
  default = ["us-east-1a", "us-east-1b"]
}
variable "vpc_cidr" {
  type    = string
  default = "10.60.0.0/16"
}
variable "kubernetes_version" {
  type    = string
  default = "1.32"
}
variable "bucket_prefix" {
  type        = string
  default     = "crs"
  description = "Prefix of bucket names; ignored when fixed_bucket_names is true"
}
variable "fixed_bucket_names" {
  type        = bool
  default     = false
  description = "Use the bare names the manifests ask for (loan-documents, ...). Test only: real S3 names are global."
}
variable "enable_flow_logs" {
  type    = bool
  default = true
}
variable "enable_eks_addons" {
  type    = bool
  default = true
}
variable "endpoint_public_access" {
  type    = bool
  default = false
}
variable "oidc_issuer_override" {
  type    = string
  default = ""
}
variable "node_groups" {
  type = map(object({
    instance_types = list(string)
    min_size       = number
    max_size       = number
    desired_size   = number
    disk_gb        = number
    labels         = map(string)
    taints = list(object({
      key    = string
      value  = string
      effect = string
    }))
    ami_type = string
  }))
  default = {
    system = {
      instance_types = ["m6i.large"], min_size = 2, max_size = 3, desired_size = 2, disk_gb = 50
      labels         = { role = "system" }, taints = [], ami_type = "AL2023_x86_64_STANDARD"
    }
    data = {
      instance_types = ["r6i.xlarge"], min_size = 3, max_size = 6, desired_size = 3, disk_gb = 100
      labels         = { role = "data" }, taints = [], ami_type = "AL2023_x86_64_STANDARD"
    }
    gpu = {
      instance_types = ["g5.xlarge"], min_size = 0, max_size = 1, desired_size = 0, disk_gb = 100
      labels         = { role = "gpu" }
      taints         = [{ key = "nvidia.com/gpu", value = "true", effect = "NO_SCHEDULE" }]
      ami_type       = "AL2023_x86_64_NVIDIA"
    }
  }
}

data "aws_caller_identity" "current" {}

locals {
  # Image repositories: one per first-party image built by the Makefile.
  ecr_repositories = ["credit-risk-api", "credit-risk-consumers", "flink-pyflink", "dbt-clickhouse", "feast-repo", "promoter", "scoring", "model-monitoring"]

  buckets = {
    "loan-documents" = { expire_noncurrent_days = 90 }
    "mlflow"         = { expire_noncurrent_days = 90 }
    "training-data"  = {}
    "feast-registry" = { expire_noncurrent_days = 30 }
    "triton-models"  = { expire_noncurrent_days = 30 }
    "model-bundles"  = { expire_noncurrent_days = 30 }
    "flink-state"    = { expire_days = 14 }
    "pg-backups"     = { expire_days = 35, expire_noncurrent_days = 7 }
  }

  # crs/<namespace>/<secret>, the entries platform/foundation/external-secrets/secret-mappings reads.
  secret_names = [
    "api-gateway/api-secrets", "api-gateway/audit-secrets", "api-gateway/kafka-client-credentials",
    "data-services/cdc-db-secrets", "data-services/db-secrets", "data-services/kafka-client-credentials",
    "data-services/minio-root-credentials", "data-services/ops-db-credentials",
    "feature-registry/feast-redis-auth", "feature-registry/feast-redis-server-auth",
    "feature-registry/feast-registry-writer", "feature-registry/kafka-client-credentials",
    "identity/keycloak-admin", "identity/keycloak-clients", "identity/keycloak-db-credentials",
    "kserve/feast-registry-reader", "kserve/knative-kafka-auth", "kserve/model-bundles-reader",
    "kserve/monitoring-clickhouse-reader",
    "model-serving/model-serving-minio-credentials", "model-serving/promoter-storage-writer",
    "model-serving/triton-models-reader",
    "portals/portal-secrets",
  ]
}

module "network" {
  source = "../../modules/network"
  name   = var.name
  cidr   = var.vpc_cidr
  azs    = var.azs

  enable_flow_logs      = var.enable_flow_logs
  flow_logs_kms_key_arn = null
}

module "kms" {
  source      = "../../modules/kms"
  name_prefix = "crs"
}

module "eks" {
  source                 = "../../modules/eks"
  name                   = var.name
  kubernetes_version     = var.kubernetes_version
  subnet_ids             = module.network.private_subnet_ids
  node_security_group_id = module.network.nodes_security_group_id
  secrets_kms_key_arn    = module.kms.key_arns["eks-secrets"]
  ebs_kms_key_arn        = module.kms.key_arns["ebs"]
  endpoint_public_access = var.endpoint_public_access
  enable_addons          = var.enable_eks_addons
  oidc_issuer_override   = var.oidc_issuer_override
  node_groups            = var.node_groups
}

module "ecr" {
  source       = "../../modules/ecr"
  name_prefix  = "crs"
  repositories = local.ecr_repositories
  kms_key_arn  = module.kms.key_arns["s3"]
}

module "storage" {
  source      = "../../modules/storage"
  name_prefix = var.bucket_prefix
  fixed_names = var.fixed_bucket_names
  kms_key_arn = module.kms.key_arns["s3"]
  buckets     = local.buckets
}

module "secrets" {
  source       = "../../modules/secret-store"
  secret_names = local.secret_names
  kms_key_arn  = module.kms.key_arns["secrets"]
}

module "iam" {
  source            = "../../modules/iam"
  name_prefix       = var.name
  oidc_provider_arn = module.eks.oidc_provider_arn
  oidc_host         = module.eks.oidc_host
  bucket_arns       = module.storage.bucket_arns
  kms_key_arns      = module.kms.key_arns
  secrets_path_arns = ["arn:aws:secretsmanager:${var.region}:${data.aws_caller_identity.current.account_id}:secret:crs/*"]
}
