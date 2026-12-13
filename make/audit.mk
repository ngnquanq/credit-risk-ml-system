# E13 audit trail wiring for a Minikube cluster. The audit database is separate from `operations` and is not part of
# 03-db-init, so these targets create it. Passwords are generated here, applied to the roles over stdin and written to
# the Secret; they are never printed.

AUDIT_PG_NAMESPACE ?= data-services
AUDIT_PG_POD ?= ops-postgres-0
AUDIT_DB_HOST ?= ops-postgres.data-services.svc.cluster.local
AUDIT_API_DEPLOYMENT ?= api-service
AUDIT_RECORDER_DEPLOYMENT ?= decision-recorder
# env: generate the passwords and create Secret audit-secrets here (lab).
# eso: the ExternalSecret component supplies the Secret (eks-oss target: store writer-url, reader-url and verifier-dsn at
# crs/api-gateway/audit-secrets); this target then only creates the database and roles.
AUDIT_SECRETS_SOURCE ?= env
AUDIT_SCHEMA_DIR := services/loan-api/schema/audit
AUDIT_PSQL := kubectl exec -i -n $(AUDIT_PG_NAMESPACE) $(AUDIT_PG_POD) -- sh -c 'exec psql -q -v ON_ERROR_STOP=1 -U "$$POSTGRES_USER" -d "$$0"'


.PHONY: k8s-audit
k8s-audit: ## Provision audit and roll the API and recorder, preserving existing credentials (AUDIT_SECRETS_SOURCE=env|eso)

.PHONY: k8s-audit-rotate
k8s-audit-rotate: ## Rotate provisioned lab audit credentials, then roll the API and recorder
k8s-audit k8s-audit-rotate:
	@test "$(AUDIT_SECRETS_SOURCE)" = env -o "$(AUDIT_SECRETS_SOURCE)" = eso || (echo "AUDIT_SECRETS_SOURCE must be env or eso" && exit 2)
	@test "$@" != k8s-audit-rotate -o "$(AUDIT_SECRETS_SOURCE)" = env || (echo "Rotate ESO credentials at their source, then run k8s-audit after the Secret syncs" && exit 2)
	@test "$@" != k8s-audit-rotate -o "$(AUDIT_SECRETS_SOURCE)" != env -o -n "$$(kubectl get secret audit-secrets -n api-gateway --ignore-not-found -o name)" || (echo "Provision audit credentials with k8s-audit before rotating them" && exit 2)
	@echo "SELECT 'CREATE DATABASE audit' WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'audit') \\gexec" | $(AUDIT_PSQL) postgres
	@set -e; for f in $(AUDIT_SCHEMA_DIR)/*.sql; do echo "applying $$f"; $(AUDIT_PSQL) audit < $$f; done
	@set -e; \
	if [ "$(AUDIT_SECRETS_SOURCE)" = env ]; then \
	  existing=$$(kubectl get secret audit-secrets -n api-gateway --ignore-not-found -o name); \
	  if [ "$@" = k8s-audit-rotate ] && [ -z "$$existing" ]; then \
	    echo "Provision audit credentials with k8s-audit before rotating them"; exit 2; \
	  fi; \
	  if [ -n "$$existing" ] && [ "$@" = k8s-audit ]; then \
	    echo "Existing audit credentials preserved"; exit 0; \
	  fi; \
	  w=$$(openssl rand -hex 24); r=$$(openssl rand -hex 24); v=$$(openssl rand -hex 24); \
	  printf "BEGIN;\nALTER ROLE audit_writer PASSWORD '%s';\nALTER ROLE audit_reader PASSWORD '%s';\nALTER ROLE audit_verifier PASSWORD '%s';\nCOMMIT;\n" "$$w" "$$r" "$$v" | $(AUDIT_PSQL) audit; \
	  kubectl create secret generic audit-secrets -n api-gateway \
	    --from-literal=writer-url="postgresql+asyncpg://audit_writer:$$w@$(AUDIT_DB_HOST):5432/audit" \
	    --from-literal=reader-url="postgresql+asyncpg://audit_reader:$$r@$(AUDIT_DB_HOST):5432/audit" \
	    --from-literal=verifier-dsn="postgresql://audit_verifier:$$v@$(AUDIT_DB_HOST):5432/audit" \
	    --dry-run=client -o yaml | kubectl apply -f - > /dev/null; \
	  echo "Secret audit-secrets written (writer-url, reader-url, verifier-dsn)"; \
	else \
	  echo "Set the passwords of audit_writer, audit_reader and audit_verifier and store the three URLs in crs/api-gateway/audit-secrets (component platform/foundation/external-secrets/components/audit-secrets)"; \
	fi
	kubectl rollout restart deployment/$(AUDIT_API_DEPLOYMENT) deployment/$(AUDIT_RECORDER_DEPLOYMENT) -n api-gateway
	kubectl rollout status deployment/$(AUDIT_API_DEPLOYMENT) -n api-gateway --timeout=300s
	kubectl rollout status deployment/$(AUDIT_RECORDER_DEPLOYMENT) -n api-gateway --timeout=300s

.PHONY: k8s-decision-recorder
k8s-decision-recorder: ## Deploy the decision recorder and the daily audit verification job
	kubectl apply -k services/loan-api/deploy/decision-recorder/

.PHONY: chaos-drill
chaos-drill: ## Failover drill under load: make chaos-drill TARGET=scoring|kafka-1|ops-db|api|decision-recorder|keycloak-0
	TARGET=$(TARGET) scripts/chaos/drill.sh

.PHONY: restore-drill
restore-drill: ## Restore the operational DB from backup into a new cluster and check RPO/RTO
	scripts/chaos/restore.sh
