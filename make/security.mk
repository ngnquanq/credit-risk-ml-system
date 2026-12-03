# Secrets at rest (docs/security/key-management.md O2, O7; docs/security/configuration-and-secrets.md).
.PHONY: k8s-etcd-encryption k8s-etcd-encryption-rotate

k8s-etcd-encryption: ## Lab: encrypt Secrets in etcd (aescbc), restart the API server if needed, rewrite all Secrets, prove k8s:enc:
	@bash scripts/security/etcd_encryption.sh

k8s-etcd-encryption-rotate: ## Lab: add a new first key, keep the old ones for reading, rewrite all Secrets
	@bash scripts/security/etcd_encryption.sh --rotate
