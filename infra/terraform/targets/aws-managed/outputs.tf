# The first outputs have the names and shapes target eks-oss prints, so its render_outputs.py reads them unchanged.
output "region" { value = var.region }
output "cluster_name" { value = module.eks.cluster_name }
output "bucket_names" { value = module.storage.bucket_names }
output "kms_aliases" { value = module.kms.aliases }
output "kms_key_ids" { value = module.kms.key_ids }
output "irsa_role_arns" { value = module.iam.role_arns }
output "irsa_service_accounts" { value = module.iam.service_accounts }
output "ecr_repository_urls" { value = module.ecr.repository_urls }
output "secret_names" {
  value = concat(
    flatten(module.secrets[*].secret_names),
    module.msk.platform_secret_names,
    [module.elasticache.auth_secret_name],
  )
}
output "emulator_endpoint" { value = var.emulator_endpoint }

# Managed services (read by render_outputs.py of this target).
output "rds_address" { value = module.rds.address }
output "rds_port" { value = module.rds.port }
output "rds_db_name" { value = module.rds.db_name }
output "rds_master_username" { value = module.rds.master_username }
output "msk_bootstrap_brokers_sasl_scram" { value = module.msk.bootstrap_brokers_sasl_scram }
output "msk_scram_secret_names" { value = module.msk.scram_secret_names }
output "msk_replication_factor" { value = module.msk.replication_factor }
output "msk_min_insync_replicas" { value = module.msk.min_insync_replicas }
output "redis_primary_endpoint" { value = module.elasticache.primary_endpoint }
output "redis_port" { value = module.elasticache.port }
