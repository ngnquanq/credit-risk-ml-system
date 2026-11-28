# Test environment: Minikube plus the AWS Emulator on the lab (infra/emulator/run.sh start).
# Credentials: AWS_SHARED_CREDENTIALS_FILE=$HOME/crs-logs/p0/emulator-home/9297/emulator_credentials
# CA:          AWS_CA_BUNDLE=$HOME/crs-logs/p0/emulator-ca.pem   (run.sh ca)
emulator_endpoint  = "https://192.168.49.50:9297"
fixed_bucket_names = true
# The emulator accepts EKS clusters, node groups and the OIDC provider as objects only; add-ons are not tried.
enable_eks_addons = false
# The emulator reports no OIDC issuer for the cluster.
oidc_issuer_override = "https://oidc.eks.us-east-1.crs.test/id/EMULATOR"
# The emulator has no CloudWatch Logs.
enable_flow_logs = false
