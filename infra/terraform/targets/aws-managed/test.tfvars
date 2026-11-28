# Test environment: Minikube plus the AWS Emulator on the lab (infra/emulator/run.sh start).
# Credentials: AWS_SHARED_CREDENTIALS_FILE=$HOME/crs-logs/p0/emulator-home/9297/emulator_credentials
# CA:          AWS_CA_BUNDLE=$HOME/crs-logs/p0/emulator-home/9297/ca.pem   (run.sh ca)
# Master password: export TF_VAR_rds_master_password=... (never in a file that is committed)
emulator_endpoint  = "https://192.168.49.50:9297"
fixed_bucket_names = true
# The emulator accepts EKS clusters, node groups and the OIDC provider as objects only; add-ons are not tried.
enable_eks_addons = false
# The emulator reports no OIDC issuer for the cluster. Not the URL of target A: an OIDC provider URL is unique per account.
oidc_issuer_override = "https://oidc.eks.us-east-1.crs.test/id/EMULATOR-B"
# The emulator has no CloudWatch Logs (VPC flow logs, MSK broker logs, ElastiCache slow log, RDS exports and monitoring).
enable_flow_logs      = false
msk_enable_logs       = false
redis_enable_logs     = false
rds_enable_monitoring = false

# MSK: two or more brokers advertise the same address on the emulator, so the data plane works with one only.
# The brokers present the emulator CA: pass -var msk_ca_certificate_file=$AWS_CA_BUNDLE (the make target does).
msk_broker_count  = 1
msk_instance_type = "kafka.t3.small"
msk_volume_gb     = 10
# The emulator ignores everything below that costs money on AWS; the sizes stay small anyway.
rds_instance_class        = "db.t3.micro"
rds_allocated_storage     = 20
rds_multi_az              = false
rds_backup_retention_days = 1
rds_deletion_protection   = false
rds_skip_final_snapshot   = true
redis_node_type           = "cache.t3.micro"
redis_num_cache_clusters  = 1
# A secret is deleted at once, so a second apply after a destroy can create the same name again.
secret_recovery_window_days = 0
