# Secrets at rest (docs/security/key-management.md O2, O7; docs/security/configuration-and-secrets.md).

.PHONY: k8s-etcd-encryption
k8s-etcd-encryption: ## Lab: encrypt Secrets in etcd (aescbc), restart the API server if needed, rewrite all Secrets, prove k8s:enc:
	@bash scripts/security/etcd_encryption.sh

.PHONY: k8s-etcd-encryption-rotate
k8s-etcd-encryption-rotate: ## Lab: add a new first key, keep the old ones for reading, rewrite all Secrets
	@bash scripts/security/etcd_encryption.sh --rotate

.PHONY: k8s-secrets
k8s-secrets: ## Create runtime K8s Secrets from environment variables
	@test -n "$(OPS_DB_PASSWORD)" || (echo "OPS_DB_PASSWORD is required. Copy .env.example to .env or export it." && exit 2)
	@test -n "$(MINIO_ACCESS_KEY)" || (echo "MINIO_ACCESS_KEY is required. Copy .env.example to .env or export it." && exit 2)
	@test -n "$(MINIO_SECRET_KEY)" || (echo "MINIO_SECRET_KEY is required. Copy .env.example to .env or export it." && exit 2)
	@test -n "$(API_DB_PASSWORD)" -a -n "$(RECORDER_DB_PASSWORD)" || (echo "API_DB_PASSWORD and RECORDER_DB_PASSWORD are required (see .env.example)." && exit 2)
	@test -n "$(CH_PIPELINE_PASSWORD)" -a -n "$(CH_FEATURES_PASSWORD)" || (echo "CH_PIPELINE_PASSWORD and CH_FEATURES_PASSWORD are required (see .env.example)." && exit 2)
	@test -n "$(APP_PII_KEKS)" -a -n "$(APP_PII_HMAC_KEY)" || (echo "APP_PII_KEKS and APP_PII_HMAC_KEY are required (ADR-0014, see .env.example)." && exit 2)
	kubectl create ns api-gateway || true
	kubectl create ns data-services || true
	@kubectl create secret generic db-secrets -n data-services --from-literal=POSTGRES_PASSWORD="$(OPS_DB_PASSWORD)" --dry-run=client -o yaml | kubectl apply -f -
	@kubectl create secret generic clickhouse-credentials -n data-services --from-literal=CH_PIPELINE_PASSWORD="$(CH_PIPELINE_PASSWORD)" --from-literal=CH_FEATURES_PASSWORD="$(CH_FEATURES_PASSWORD)" --dry-run=client -o yaml | kubectl apply -f -
	@kubectl create secret generic minio-root-credentials -n data-services --from-literal=MINIO_ROOT_USER="$(MINIO_ACCESS_KEY)" --from-literal=MINIO_ROOT_PASSWORD="$(MINIO_SECRET_KEY)" --dry-run=client -o yaml | kubectl apply -f -
	@kubectl create secret generic api-secrets -n api-gateway --from-literal=OPS_DB_PASSWORD="$(OPS_DB_PASSWORD)" --from-literal=API_DB_PASSWORD="$(API_DB_PASSWORD)" --from-literal=RECORDER_DB_PASSWORD="$(RECORDER_DB_PASSWORD)" --from-literal=MINIO_ACCESS_KEY="$(MINIO_ACCESS_KEY)" --from-literal=MINIO_SECRET_KEY="$(MINIO_SECRET_KEY)" --from-literal=APP_PII_KEKS="$(APP_PII_KEKS)" --from-literal=APP_PII_HMAC_KEY="$(APP_PII_HMAC_KEY)" --dry-run=client -o yaml | kubectl apply -f -

.PHONY: k8s-identity-secrets
k8s-identity-secrets: ## Create Keycloak secrets from environment variables (never from files in git)
	@test -n "$(KEYCLOAK_ADMIN_PASSWORD)" || (echo "KEYCLOAK_ADMIN_PASSWORD is required (see .env.example)" && exit 2)
	@test -n "$(KEYCLOAK_DB_PASSWORD)" || (echo "KEYCLOAK_DB_PASSWORD is required (see .env.example)" && exit 2)
	@test -n "$(STAFF_PORTAL_CLIENT_SECRET)" || (echo "STAFF_PORTAL_CLIENT_SECRET is required (see .env.example)" && exit 2)
	@test -n "$(APPLICANT_PORTAL_CLIENT_SECRET)" || (echo "APPLICANT_PORTAL_CLIENT_SECRET is required (see .env.example)" && exit 2)
	@test -n "$(DECISION_RECORDER_CLIENT_SECRET)" || (echo "DECISION_RECORDER_CLIENT_SECRET is required (see .env.example)" && exit 2)
	@test -n "$(SUPERSET_CLIENT_SECRET)" || (echo "SUPERSET_CLIENT_SECRET is required (see .env.example)" && exit 2)
	kubectl apply -f platform/foundation/identity/00-namespace.yaml
	@kubectl create secret generic keycloak-admin -n identity --from-literal=username=admin --from-literal=password="$(KEYCLOAK_ADMIN_PASSWORD)" --dry-run=client -o yaml | kubectl apply -f -
	@kubectl create secret generic keycloak-db-credentials -n identity --type=kubernetes.io/basic-auth --from-literal=username=keycloak --from-literal=password="$(KEYCLOAK_DB_PASSWORD)" --dry-run=client -o yaml | kubectl apply -f -
	@kubectl create secret generic keycloak-clients -n identity --from-literal=staff-portal="$(STAFF_PORTAL_CLIENT_SECRET)" --from-literal=applicant-portal="$(APPLICANT_PORTAL_CLIENT_SECRET)" --from-literal=decision-recorder="$(DECISION_RECORDER_CLIENT_SECRET)" --from-literal=superset="$(SUPERSET_CLIENT_SECRET)" --dry-run=client -o yaml | kubectl apply -f -

.PHONY: k8s-identity
k8s-identity: k8s-identity-secrets k8s-certificates ## Deploy Keycloak with the staff and customers realms (E11)
	kubectl apply -f platform/foundation/identity/01-keycloak-db.yaml
	kubectl create configmap keycloak-realms -n identity --from-file=platform/foundation/identity/realms/ --dry-run=client -o yaml | kubectl apply -f -
	kubectl create configmap keycloak-password-blocklist -n identity --from-file=common-passwords.txt=platform/foundation/identity/password-blocklist/common-passwords.txt --dry-run=client -o yaml | kubectl apply -f -
	kubectl create configmap keycloak-login-theme -n identity --from-file=platform/foundation/identity/themes/crs-lending/login/theme.properties --from-file=platform/foundation/identity/themes/crs-lending/login/resources/ --dry-run=client -o yaml | kubectl apply -f -
	kubectl apply -k platform/foundation/identity/
	kubectl rollout status statefulset/keycloak -n identity --timeout=300s

.PHONY: k8s-cert-manager
k8s-cert-manager: ## Install the shared cert-manager controller and CRDs
	kubectl apply -f platform/foundation/certificates/cert-manager.yaml
	kubectl wait --for=condition=established --timeout=120s crd/certificates.cert-manager.io crd/issuers.cert-manager.io crd/clusterissuers.cert-manager.io
	kubectl rollout status --timeout=600s deployment/cert-manager-webhook -n cert-manager

.PHONY: k8s-certificates
k8s-certificates: k8s-cert-manager ## Create the internal CA (root certificate and the crs-internal-ca issuer)
	kubectl apply -k platform/foundation/certificates/issuers/
	kubectl wait --for=condition=Ready --timeout=120s certificate/crs-internal-ca-root -n cert-manager
	kubectl wait --for=condition=Ready --timeout=120s clusterissuer/crs-internal-ca

.PHONY: k8s-network-policies
k8s-network-policies: ## Refuse ingress from unlisted namespaces to identity, api-gateway, data-services, feature-registry (after those exist)
	kubectl apply -f platform/foundation/network-policies/ingress-allow-list.yaml

.PHONY: k8s-external-secrets
k8s-external-secrets: ## Install External Secrets Operator (pinned v2.15.0), the AWS Secrets Manager store and the ExternalSecrets (needs Secret external-secrets/aws-credentials; not part of any other target)
	kubectl apply --server-side -k platform/foundation/external-secrets/
	kubectl wait --for=condition=established --timeout=120s crd/clustersecretstores.external-secrets.io crd/externalsecrets.external-secrets.io
	kubectl rollout status deployment/external-secrets -n external-secrets --timeout=180s
	kubectl rollout status deployment/external-secrets-webhook -n external-secrets --timeout=180s
	for ns in data-services api-gateway feature-registry model-serving kserve portals identity; do kubectl create ns $$ns --dry-run=client -o yaml | kubectl apply -f -; done
	kubectl apply -k platform/foundation/external-secrets/stores/
	kubectl apply -k platform/foundation/external-secrets/secret-mappings/
	kubectl wait --for=condition=Ready --timeout=180s -k platform/foundation/external-secrets/secret-mappings/

.PHONY: k8s-transport-ca
k8s-transport-ca: ## Publish the internal CA certificate as the kafka-ca and redis-ca ConfigMaps that clients mount (needs make k8s-certificates)
	@ca="$$(kubectl get secret crs-internal-ca-root -n cert-manager -o jsonpath='{.data.tls\.crt}' | base64 -d)" && test -n "$$ca" && \
	for pair in data-services:kafka-ca api-gateway:kafka-ca feature-registry:kafka-ca feature-registry:redis-ca; do \
		kubectl create configmap $${pair##*:} -n $${pair%%:*} --from-literal=ca.crt="$$ca" --dry-run=client -o yaml | kubectl apply -f - ; \
	done
