# E13 audit trail wiring for a Minikube cluster. The audit database is separate from `operations` and is not part of
# 03-db-init, so this target creates it. Passwords are generated here, applied to the roles over stdin and written to
# the Secret; they are never printed.

AUDIT_PG_NAMESPACE ?= data-services
AUDIT_PG_POD ?= ops-postgres-0
AUDIT_DB_HOST ?= ops-postgres.data-services.svc.cluster.local
AUDIT_API_DEPLOYMENT ?= api-service
# env: generate the passwords and create Secret audit-secrets here (lab).
# eso: the ExternalSecret component supplies the Secret (eks-oss target: store writer-url, reader-url and verifier-dsn at
# crs/api-gateway/audit-secrets); this target then only creates the database and roles.
AUDIT_SECRETS_SOURCE ?= env
AUDIT_SCHEMA_DIR := services/loan-api/schema/audit
AUDIT_PSQL := kubectl exec -i -n $(AUDIT_PG_NAMESPACE) $(AUDIT_PG_POD) -- sh -c 'exec psql -q -v ON_ERROR_STOP=1 -U "$$POSTGRES_USER" -d "$$0"'

.PHONY: k8s-audit
k8s-audit: ## Create the audit database, roles and Secret audit-secrets, then restart the API (AUDIT_SECRETS_SOURCE=env|eso)
	@test "$(AUDIT_SECRETS_SOURCE)" = env -o "$(AUDIT_SECRETS_SOURCE)" = eso || (echo "AUDIT_SECRETS_SOURCE must be env or eso" && exit 2)
	@echo "SELECT 'CREATE DATABASE audit' WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'audit') \\gexec" | $(AUDIT_PSQL) postgres
	@for f in $(AUDIT_SCHEMA_DIR)/*.sql; do echo "applying $$f"; $(AUDIT_PSQL) audit < $$f; done
	@if [ "$(AUDIT_SECRETS_SOURCE)" = env ]; then \
	  w=$$(openssl rand -hex 24); r=$$(openssl rand -hex 24); v=$$(openssl rand -hex 24); \
	  printf "ALTER ROLE audit_writer PASSWORD '%s';\nALTER ROLE audit_reader PASSWORD '%s';\nALTER ROLE audit_verifier PASSWORD '%s';\n" "$$w" "$$r" "$$v" | $(AUDIT_PSQL) audit; \
	  kubectl create secret generic audit-secrets -n api-gateway \
	    --from-literal=writer-url="postgresql+asyncpg://audit_writer:$$w@$(AUDIT_DB_HOST):5432/audit" \
	    --from-literal=reader-url="postgresql+asyncpg://audit_reader:$$r@$(AUDIT_DB_HOST):5432/audit" \
	    --from-literal=verifier-dsn="postgresql://audit_verifier:$$v@$(AUDIT_DB_HOST):5432/audit" \
	    --dry-run=client -o yaml | kubectl apply -f - > /dev/null; \
	  echo "Secret audit-secrets written (writer-url, reader-url, verifier-dsn)"; \
	else \
	  echo "Set the passwords of audit_writer, audit_reader and audit_verifier and store the three URLs in crs/api-gateway/audit-secrets (component platform/foundation/external-secrets/components/audit-secrets)"; \
	fi
	kubectl rollout restart deployment/$(AUDIT_API_DEPLOYMENT) -n api-gateway
	kubectl rollout status deployment/$(AUDIT_API_DEPLOYMENT) -n api-gateway --timeout=300s

.PHONY: k8s-decision-recorder
k8s-decision-recorder: ## Deploy the decision recorder and the daily audit verification job
	kubectl apply -k services/loan-api/deploy/decision-recorder/

.PHONY: chaos-drill
chaos-drill: ## Failover drill under load: make chaos-drill TARGET=scoring|kafka-1|ops-db|api|decision-recorder|keycloak-0
	TARGET=$(TARGET) scripts/chaos/drill.sh

.PHONY: restore-drill
restore-drill: ## Restore the operational DB from backup into a new cluster and check RPO/RTO
	scripts/chaos/restore.sh
