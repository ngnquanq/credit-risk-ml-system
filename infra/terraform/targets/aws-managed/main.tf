# Target B, aws-managed: the platform on EKS with the stateful backbone as AWS managed services.
#   RDS for PostgreSQL 15   operational database (logical replication for Debezium)
#   MSK                     Kafka, SASL/SCRAM over TLS
#   ElastiCache for Redis   Feast online store, non-cluster mode, TLS and AUTH
# Everything target A (eks-oss) has is here too, through the same shared modules: network, EKS, KMS, ECR, S3, Secrets
# Manager and the IRSA roles. ClickHouse, Keycloak, Triton, Flink and Debezium Connect stay on EKS.

variable "name" {
  type    = string
  default = "crs-aws-managed"
}
variable "name_prefix" {
  type        = string
  default     = "crs"
  description = "Prefix of the KMS aliases and ECR repositories (a second stack in one account needs another prefix)"
}
variable "secret_prefix" {
  type        = string
  default     = "crs"
  description = "Path prefix of the Secrets Manager entries Terraform writes (<prefix>/<namespace>/<secret>). Keep crs: put_secrets.py and the ExternalSecrets in platform/foundation/external-secrets/secret-mappings read crs/<namespace>/<secret>, so a different prefix needs those changed too; create_secret_containers=false stays the way to share one account."
}
variable "create_secret_containers" {
  type        = bool
  default     = true
  description = "Create the empty crs/* secrets that put_secrets.py fills (shared module secret-store). Off for a second stack in the same account."
}
variable "azs" {
  type    = list(string)
  default = ["us-east-1a", "us-east-1b", "us-east-1c"]
}
variable "vpc_cidr" {
  type    = string
  default = "10.61.0.0/16"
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
    # No data node group of 3 large nodes as in target A: the databases and the broker are managed services.
    system = {
      instance_types = ["m6i.large"], min_size = 2, max_size = 3, desired_size = 2, disk_gb = 50
      labels         = { role = "system" }, taints = [], ami_type = "AL2023_x86_64_STANDARD"
    }
    data = {
      instance_types = ["r6i.xlarge"], min_size = 2, max_size = 4, desired_size = 2, disk_gb = 100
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

# RDS
variable "rds_master_password" {
  type        = string
  ephemeral   = true
  sensitive   = true
  description = "Master password of ops_admin (the same value as OPS_DB_PASSWORD that put_secrets.py writes). Set with TF_VAR_rds_master_password; write-only, never in plan or state."
}
variable "rds_master_password_version" {
  type    = number
  default = 1
}
variable "rds_instance_class" {
  type    = string
  default = "db.m6g.large"
}
variable "rds_allocated_storage" {
  type    = number
  default = 100
}
variable "rds_multi_az" {
  type    = bool
  default = true
}
variable "rds_backup_retention_days" {
  type    = number
  default = 14
}
variable "rds_deletion_protection" {
  type    = bool
  default = true
}
variable "rds_skip_final_snapshot" {
  type    = bool
  default = false
}
variable "rds_enable_monitoring" {
  type    = bool
  default = true
}

# MSK
variable "msk_broker_count" {
  type        = number
  default     = 3
  description = "3 in prod. 1 on the AWS Emulator (two or more brokers advertise the same address there)."
}
variable "msk_instance_type" {
  type    = string
  default = "kafka.m5.large"
}
variable "msk_volume_gb" {
  type    = number
  default = 200
}
variable "msk_enable_logs" {
  type    = bool
  default = true
}
variable "msk_create_configuration" {
  type    = bool
  default = true
}
variable "msk_credentials_version" {
  type    = number
  default = 1
}
variable "msk_ca_certificate_file" {
  type        = string
  default     = "AmazonRootCA1.pem"
  description = "CA that signed the broker certificates, relative to this folder or absolute. Prod: Amazon Root CA 1 (SHA-256 8E:CD:E6:88:...:98:19:6E). Test: the emulator CA (-var msk_ca_certificate_file=$AWS_CA_BUNDLE)."
}

# ElastiCache
variable "redis_node_type" {
  type    = string
  default = "cache.r6g.large"
}
variable "redis_num_cache_clusters" {
  type    = number
  default = 2
}
variable "redis_enable_logs" {
  type    = bool
  default = true
}
variable "secret_recovery_window_days" {
  type    = number
  default = 7
}

data "aws_caller_identity" "current" {}

locals {
  # Image repositories: one per first-party image built by the Makefile.
  ecr_repositories = ["credit-risk-api", "credit-risk-consumers", "flink-pyflink", "dbt-clickhouse", "feast-repo", "promoter", "scoring", "model-monitoring"]

  buckets = {
    "loan-documents" = { expire_noncurrent_days = 90 }
    "mlflow"         = { expire_noncurrent_days = 90 }
    "training-data"  = { expire_noncurrent_days = 120 }
    "feast-registry" = { expire_noncurrent_days = 30 }
    "triton-models"  = { expire_noncurrent_days = 30 }
    "model-bundles"  = { expire_noncurrent_days = 30 }
    "flink-state"    = { expire_days = 14 }
    # RDS has its own backups; the bucket stays for logical dumps (pg_dump) and keeps the IRSA role set identical to target A.
    "pg-backups" = { expire_days = 35, expire_noncurrent_days = 7 }
  }

  # Entries whose values come from put_secrets.py (the eks-oss list) minus those Terraform writes here: the Kafka credentials
  # (msk), the Redis token (elasticache). db-secrets and ops-db-credentials keep their put_secrets.py source (OPS_DB_PASSWORD).
  secret_names = [
    "api-gateway/api-secrets", "api-gateway/audit-secrets",
    "data-services/app-db-secrets", "data-services/cdc-db-secrets", "data-services/clickhouse-credentials", "data-services/db-secrets",
    "data-services/minio-root-credentials", "data-services/ops-db-credentials",
    "feature-registry/feast-registry-writer",
    "identity/keycloak-admin", "identity/keycloak-clients", "identity/keycloak-db-credentials",
    "kserve/feast-registry-reader", "kserve/model-bundles-reader",
    "kserve/monitoring-clickhouse-reader",
    "model-serving/model-serving-minio-credentials", "model-serving/promoter-storage-writer",
    "model-serving/triton-models-reader",
    "portals/portal-secrets",
  ]

  # One SCRAM user per namespace that talks to Kafka; the platform secret each ExternalSecret reads carries its credentials.
  scram_users = {
    "crs-data-services" = { platform_secrets = { "${var.secret_prefix}/data-services/kafka-client-credentials" = "client" } }
    "crs-api-gateway"   = { platform_secrets = { "${var.secret_prefix}/api-gateway/kafka-client-credentials" = "client" } }
    "crs-feast"         = { platform_secrets = { "${var.secret_prefix}/feature-registry/kafka-client-credentials" = "client" } }
    "crs-kserve"        = { platform_secrets = { "${var.secret_prefix}/kserve/knative-kafka-auth" = "knative" } }
  }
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
  name_prefix = var.name_prefix
  # Dedicated keys for the managed services, so each can be revoked or audited on its own.
  dedicated_keys = ["rds", "msk", "elasticache"]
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
  name_prefix  = var.name_prefix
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
  count        = var.create_secret_containers ? 1 : 0
  source       = "../../modules/secret-store"
  secret_names = local.secret_names
  name_prefix  = "${var.secret_prefix}/"
  kms_key_arn  = module.kms.key_arns["secrets"]
}

module "iam" {
  source            = "../../modules/iam"
  name_prefix       = var.name
  oidc_provider_arn = module.eks.oidc_provider_arn
  oidc_host         = module.eks.oidc_host
  bucket_arns       = module.storage.bucket_arns
  kms_key_arns      = module.kms.key_arns
  secrets_path_arns = ["arn:aws:secretsmanager:${var.region}:${data.aws_caller_identity.current.account_id}:secret:${var.secret_prefix}/*"]
}

# Each managed service has its own KMS key (rds, msk, elasticache); the Kafka and Redis secrets use the secrets key.
module "rds" {
  source                     = "../../modules/rds"
  name                       = var.name
  vpc_id                     = module.network.vpc_id
  subnet_ids                 = module.network.private_subnet_ids
  ingress_security_group_ids = [module.network.nodes_security_group_id]
  kms_key_arn                = module.kms.key_arns["rds"]
  master_password            = var.rds_master_password
  master_password_version    = var.rds_master_password_version
  instance_class             = var.rds_instance_class
  allocated_storage          = var.rds_allocated_storage
  multi_az                   = var.rds_multi_az
  backup_retention_days      = var.rds_backup_retention_days
  deletion_protection        = var.rds_deletion_protection
  skip_final_snapshot        = var.rds_skip_final_snapshot
  enable_monitoring          = var.rds_enable_monitoring
}

module "msk" {
  source                      = "../../modules/msk"
  name                        = var.name
  vpc_id                      = module.network.vpc_id
  client_subnet_ids           = slice(module.network.private_subnet_ids, 0, min(var.msk_broker_count, length(module.network.private_subnet_ids)))
  ingress_security_group_ids  = [module.network.nodes_security_group_id]
  kms_key_arn                 = module.kms.key_arns["msk"]
  secrets_kms_key_arn         = module.kms.key_arns["secrets"]
  broker_count                = var.msk_broker_count
  instance_type               = var.msk_instance_type
  volume_gb                   = var.msk_volume_gb
  enable_logs                 = var.msk_enable_logs
  create_configuration        = var.msk_create_configuration
  scram_users                 = local.scram_users
  credentials_version         = var.msk_credentials_version
  ca_certificate_pem          = file(startswith(var.msk_ca_certificate_file, "/") ? var.msk_ca_certificate_file : "${path.module}/${var.msk_ca_certificate_file}")
  secret_recovery_window_days = var.secret_recovery_window_days
}

module "elasticache" {
  source                      = "../../modules/elasticache"
  name                        = var.name
  vpc_id                      = module.network.vpc_id
  subnet_ids                  = module.network.private_subnet_ids
  ingress_security_group_ids  = [module.network.nodes_security_group_id]
  kms_key_arn                 = module.kms.key_arns["elasticache"]
  secrets_kms_key_arn         = module.kms.key_arns["secrets"]
  node_type                   = var.redis_node_type
  num_cache_clusters          = var.redis_num_cache_clusters
  enable_logs                 = var.redis_enable_logs
  auth_secret_name            = "${var.secret_prefix}/feature-registry/feast-redis-auth"
  secret_recovery_window_days = var.secret_recovery_window_days
}
