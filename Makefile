.PHONY: k8s-target-eks-oss-eso target-eks-oss-render target-eks-oss-put-secrets k8s-target-eks-oss help build-triton build-promoter build-scoring k8s-triton k8s-promoter k8s-scoring k8s-model-buckets k8s-restart cleanup-load-test cleanup-load-test-soft k8s-secrets k8s-cnpg-operator k8s-identity-secrets k8s-identity contracts check k8s-decision-recorder k8s-portals k8s-kafka-ha k8s-ops-db-ha chaos-drill restore-drill k8s-tracing k8s-observability

# Load environment variables from root .env file
ifneq (,$(wildcard .env))
    include .env
    export
endif

# Area makefiles (one per workstream: targets, test environment, ...) so parallel work does not edit this file.
-include make/*.mk

MINIKUBE_PROFILE ?= mlops
MINIKUBE_DRIVER ?= docker
MINIKUBE_K8S_VERSION ?= v1.32.0
MINIKUBE_CPUS ?= 20
MINIKUBE_MEMORY ?= 24000
MINIKUBE_DISK ?= 80g
MINIKUBE_GPUS ?= all
MINIKUBE_CNI ?= calico
MINIKUBE_NETWORK ?= mlops
K8S_CONTEXT ?= $(MINIKUBE_PROFILE)

PYTHON ?= $(shell command -v python 2>/dev/null || command -v python3 2>/dev/null)
# Where services find each other: one definition (platform/config/endpoints)
# The tag of the images built locally; platform/config/images sets the same tag in manifests.
IMAGE_TAG ?= dev
GIT_SHA ?= $(shell git rev-parse --short HEAD 2>/dev/null || echo unknown)
TRITON_DEVICE ?= gpu
# Where `make k8s-export-training-snapshot` writes (ClickHouse s3() target). Target eks-oss sets it to the S3 endpoint and bucket.
TRAINING_EXPORT_URL ?= http://training-minio.training-data.svc.cluster.local:9000/training-data
TRAINING_EXPORT_ACCESS_KEY ?= $(MINIO_ACCESS_KEY)
TRAINING_EXPORT_SECRET_KEY ?= $(MINIO_SECRET_KEY)
TRITON_IMAGE ?= crs/tritonserver-fil:26.10
ROLLOUT_SLOW ?= 600s  # first deploy on a cold node pulls large images; used for Kafka and ClickHouse
endpoint = $(shell sed -n 's/^$(1)=//p' platform/config/endpoints/endpoints.env)
KAFKA_BOOTSTRAP_SERVERS := $(call endpoint,KAFKA_BOOTSTRAP_SERVERS)
OPS_DB_HOST_ENDPOINT := $(call endpoint,OPS_DB_HOST)

# create-network: ## Create the platform network
# 	docker network create $(NETWORK_NAME) || true

# ─── Contracts and local quality gate (ADR-0011) ───────────────────────────────
contracts: ## Regenerate cross-language contracts (OpenAPI for the portals, reason map)
	$(PYTHON) scripts/export_openapi.py
	$(PYTHON) contracts/feature_catalog/export.py reason-map contracts/reason_map.json

check: ## Local gate: lint, tests, and contracts unchanged
	ruff check --select F services/loan-api/src services tests scripts
	lint-imports
	OTEL_SDK_DISABLED=true $(PYTHON) -m pytest tests/unit tests/integration -q
	$(MAKE) contracts
	git diff --exit-code contracts/

# ─── Local UI stack (scripts/local/README.md) ──────────────────────────────────
local-ui-up: ## Keycloak + PostgreSQL (demo data) + Redis in Docker; then run the API and portals (see README)
	$(PYTHON) scripts/local/generate.py
	docker compose -f scripts/local/docker-compose.yml up -d
	@echo "Next: make local-api   |   cd portals && pnpm dev:staff   |   cd portals && pnpm dev:applicant"
	@echo "Demo users and passwords: scripts/local/.generated/credentials.txt"

local-api: ## Run the Loan API against the local stack on :8000
	cd services/loan-api/src && set -a && . ../../../scripts/local/.generated/api.env && set +a && $(PYTHON) -m uvicorn entrypoints.api.main:app --port 8000 --reload

local-ui-down: ## Stop the local stack and delete its data (demo data is re-seeded on the next up)
	docker compose -f scripts/local/docker-compose.yml down -v

# ─── Release readiness: portals, decisions, high availability, drills (E5, E12, E15) ──
k8s-decision-recorder: ## Deploy the decision recorder and the daily audit verification job
	kubectl apply -k services/loan-api/deploy/decision-recorder/

k8s-portals: ## Deploy both portals, the session Redis, ingresses and NetworkPolicies
	@test -n "$(STAFF_PORTAL_CLIENT_SECRET)" || (echo "STAFF_PORTAL_CLIENT_SECRET is required" && exit 2)
	@test -n "$(APPLICANT_PORTAL_CLIENT_SECRET)" || (echo "APPLICANT_PORTAL_CLIENT_SECRET is required" && exit 2)
	kubectl apply -k portals/deploy/
	@kubectl create secret generic portal-secrets -n portals --from-literal=staff-portal="$(STAFF_PORTAL_CLIENT_SECRET)" --from-literal=applicant-portal="$(APPLICANT_PORTAL_CLIENT_SECRET)" --dry-run=client -o yaml | kubectl apply -f -

k8s-kafka-ha: ## Replace the single broker with three (RF 3, min ISR 2); topics are recreated
	kubectl delete statefulset kafka-broker -n data-services --ignore-not-found
	kubectl apply -f platform/foundation/integration/message-broker/ha/01-kafka-ha.yaml
	kubectl rollout status statefulset/kafka-broker -n data-services --timeout=600s

k8s-ops-db-ha: k8s-cnpg-operator ## Operational DB on CloudNativePG with WAL archiving to MinIO
	kubectl apply -f platform/storage/operational-db/03-db-init.yaml
	kubectl apply -f platform/storage/operational-db/ha/ops-db-cnpg.yaml
	kubectl wait --for=condition=Ready cluster/ops-db -n data-services --timeout=600s

chaos-drill: ## Failover drill under load: make chaos-drill TARGET=scoring|kafka-1|ops-db|api|decision-recorder|keycloak-0
	TARGET=$(TARGET) scripts/chaos/drill.sh

restore-drill: ## Restore the operational DB from backup into a new cluster and check RPO/RTO
	scripts/chaos/restore.sh

# ─── Port-forward shortcuts ────────────────────────────────────────────────────
pf-clickhouse: ## Port-forward ClickHouse HTTP API to localhost:8123 (for local notebooks)
	@echo "ClickHouse available at localhost:8123"
	@echo "Python: clickhouse_connect.get_client(host='localhost', port=8123)"
	kubectl port-forward -n data-services svc/clickhouse-server 8123:8123

pf-mlflow: ## Port-forward MLflow UI to localhost:5000
	@echo "MLflow UI available at http://localhost:5000"
	kubectl port-forward -n model-registry svc/mlflow 5000:80

pf-minio-training: ## Port-forward training MinIO API (9000) and console (9090) to localhost
	@echo "MinIO API: localhost:9000  |  Console: http://localhost:9090"
	@echo "Credentials: use MINIO_ACCESS_KEY / MINIO_SECRET_KEY from your local .env"
	kubectl port-forward -n training-data svc/training-minio 9000:9000 &
	kubectl port-forward -n training-data svc/training-minio-console 9090:9090

pf-kafka-ui: ## Port-forward Kafka UI to localhost:8080
	@echo "Kafka UI available at http://localhost:8080"
	kubectl port-forward -n data-services svc/kafka-ui 8080:8080

pf-postgres: ## Port-forward PgBouncer to localhost:6432 (connection-pooled access to ops-postgres)
	@echo "PostgreSQL available at localhost:6432 (via PgBouncer)"
	@echo "psql: PGPASSWORD=$$OPS_DB_PASSWORD psql -h localhost -p 6432 -U ops_admin -d operations"
	kubectl port-forward -n data-services svc/ops-pgbouncer 6432:6432

pf-kafka: ## Port-forward Kafka broker to localhost:9092 (for load tests / local consumers)
	@echo "Kafka broker available at localhost:9092"
	kubectl port-forward -n data-services svc/kafka-broker 9092:9092

k8s-restart: ## Resume the platform after `minikube stop` (resubmits Flink jobs, re-registers Debezium; idempotent)
	./scripts/restart-platform.sh

cleanup-load-test: ## Reset platform state after an E2E load test (hard mode)
	./scripts/cleanup_load_test.sh --mode hard

cleanup-load-test-soft: ## Reset offsets after a load test, preserving CDC slot/topic state
	@test -n "$(TEST_START_TS)" || (echo "TEST_START_TS is required, e.g. make cleanup-load-test-soft TEST_START_TS=2026-04-27T12:00:00Z" && exit 2)
	./scripts/cleanup_load_test.sh --mode soft --test-start-ts "$(TEST_START_TS)"

k8s-up: ## Start the Minikube profile exactly as the lab runs it (GPUs, Calico, network mlops; empty MINIKUBE_GPUS= for no GPU)
	@echo "WARNING: changing MINIKUBE_K8S_VERSION on an existing profile resets the cluster; see docs/03-handoff/test-env-runbook.md"
	minikube start -p $(MINIKUBE_PROFILE) --kubernetes-version=$(MINIKUBE_K8S_VERSION) --driver=$(MINIKUBE_DRIVER) --container-runtime=docker --cpus=$(MINIKUBE_CPUS) --memory=$(MINIKUBE_MEMORY) --disk-size=$(MINIKUBE_DISK) $(if $(MINIKUBE_GPUS),--gpus=$(MINIKUBE_GPUS)) --cni=$(MINIKUBE_CNI) --network=$(MINIKUBE_NETWORK)
	minikube -p $(MINIKUBE_PROFILE) addons enable ingress
	minikube -p $(MINIKUBE_PROFILE) addons enable metrics-server
	minikube -p $(MINIKUBE_PROFILE) addons enable storage-provisioner
	minikube -p $(MINIKUBE_PROFILE) addons enable default-storageclass
	$(if $(MINIKUBE_GPUS),minikube -p $(MINIKUBE_PROFILE) addons enable nvidia-device-plugin)
	kubectl apply -k platform/foundation/ingress-nginx

build-api: ## Build the API Docker image for K8s (loads into Minikube if driver=docker)
	@echo "Building API image for System..."
	@eval $$(minikube -p $(MINIKUBE_PROFILE) docker-env) && \
	docker build -t ngnquanq/credit-risk-api:$(IMAGE_TAG) -f services/loan-api/Dockerfile .
	@echo "API image built and loaded into Minikube"

build-consumers: ## Build Consumer Services image for K8s
	@echo "Building Consumers image for System..."
	@eval $$(minikube -p $(MINIKUBE_PROFILE) docker-env) && \
	docker build -t ngnquanq/credit-risk-consumers:$(IMAGE_TAG) -f services/loan-api/src/entrypoints/Dockerfile .
	@echo "Consumers image built and loaded into Minikube"

build-dbt: ## Build dbt-clickhouse image into Minikube (required before k8s-core deploys the dbt Job)
	@echo "Building dbt-clickhouse image for System..."
	@eval $$(minikube -p $(MINIKUBE_PROFILE) docker-env) && \
	docker build -t dbt-clickhouse:$(IMAGE_TAG) ./ml_data_mart
	@echo "dbt-clickhouse image built and loaded into Minikube"

build-flink: ## Build PyFlink image into Minikube (required before k8s-streaming)
	@echo "Building PyFlink image for System..."
	@eval $$(minikube -p $(MINIKUBE_PROFILE) docker-env) && \
	docker build -t flink-pyflink:$(IMAGE_TAG) -f services/stream-features/flink/Dockerfile services/stream-features/flink
	@echo "PyFlink image built and loaded into Minikube"

build-feast-repo: ## Build and push Feast repo image to DockerHub (required before k8s-feature-registry)
	@echo "Building and pushing Feast repo image..."
	docker build -t ngnquanq/feast-repo:v18 ./services/feature-store/feast_repo/
	docker push ngnquanq/feast-repo:v18
	@echo "Feast repo image pushed to DockerHub"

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

CNPG_VERSION ?= 1.24.1

k8s-cnpg-operator: ## Install the CloudNativePG operator (E11/E15 databases)
	kubectl apply --server-side -f https://raw.githubusercontent.com/cloudnative-pg/cloudnative-pg/release-1.24/releases/cnpg-$(CNPG_VERSION).yaml
	kubectl rollout status deployment/cnpg-controller-manager -n cnpg-system --timeout=180s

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

k8s-identity: k8s-identity-secrets k8s-certificates ## Deploy Keycloak with the staff and customers realms (E11)
	kubectl apply -f platform/foundation/identity/01-keycloak-db.yaml
	kubectl create configmap keycloak-realms -n identity --from-file=platform/foundation/identity/realms/ --dry-run=client -o yaml | kubectl apply -f -
	kubectl create configmap keycloak-password-blocklist -n identity --from-file=common-passwords.txt=platform/foundation/identity/password-blocklist/common-passwords.txt --dry-run=client -o yaml | kubectl apply -f -
	kubectl create configmap keycloak-login-theme -n identity --from-file=platform/foundation/identity/themes/crs-lending/login/theme.properties --from-file=platform/foundation/identity/themes/crs-lending/login/resources/ --dry-run=client -o yaml | kubectl apply -f -
	kubectl apply -k platform/foundation/identity/
	kubectl rollout status statefulset/keycloak -n identity --timeout=300s

.PHONY: k8s-app-db-roles
k8s-app-db-roles: ## Provision the least-privilege database roles of the API and the decision recorder (after the schema, before they deploy)
	@test -n "$$API_DB_PASSWORD" -a -n "$$RECORDER_DB_PASSWORD" || (echo "API_DB_PASSWORD and RECORDER_DB_PASSWORD are required (see .env.example)." && exit 2)
	@kubectl create secret generic app-db-secrets -n data-services --from-literal=API_DB_PASSWORD="$$API_DB_PASSWORD" --from-literal=RECORDER_DB_PASSWORD="$$RECORDER_DB_PASSWORD" --dry-run=client -o yaml | kubectl apply -f -
	@job=$$(kubectl create -f platform/storage/operational-db/app-roles-job.yaml -o name) && kubectl wait -n data-services --for=condition=complete "$$job" --timeout=120s

.PHONY: k8s-cdc
k8s-cdc: ## Provision the CDC role and reconcile the Debezium connector
	@test -n "$$CDC_DB_PASSWORD" || (echo "CDC_DB_PASSWORD is required (see .env.example)." && exit 2)
	@printf '%s' "$$CDC_DB_PASSWORD" | kubectl create secret generic cdc-db-secrets -n data-services --from-file=CDC_DB_PASSWORD=/dev/stdin --dry-run=client -o yaml | kubectl apply -f -
	@job=$$(kubectl create -f platform/storage/operational-db/cdc-role-job.yaml -o name) && kubectl wait -n data-services --for=condition=complete "$$job" --timeout=120s
	kubectl delete job cdc-connector-init -n data-services --ignore-not-found
	kubectl apply -k platform/foundation/integration/cdc/
	kubectl rollout restart deployment/debezium-connect -n data-services
	kubectl rollout status deployment/debezium-connect -n data-services --timeout=180s
	kubectl apply -f platform/foundation/integration/cdc/02-connector-init.yaml
	kubectl wait -n data-services --for=condition=complete job/cdc-connector-init --timeout=180s

k8s-shared-config: ## Create the shared-endpoints ConfigMap in every namespace that reads it (public addresses only)
	for ns in data-services api-gateway feature-registry model-registry model-serving kserve portals identity; do kubectl create ns $$ns --dry-run=client -o yaml | kubectl apply -f -; done
	kubectl apply -k platform/config/namespaces

.PHONY: k8s-preflight
k8s-preflight: ## Check the tools and the interpreter the deploy targets call before starting
	@missing=""; for t in kubectl minikube docker; do command -v $$t >/dev/null 2>&1 || missing="$$missing $$t"; done; \
	test -n "$(PYTHON)" || missing="$$missing python"; \
	if [ -n "$$missing" ]; then echo "Missing required tools:$$missing" >&2; exit 2; fi

k8s-core: k8s-preflight build-dbt ## Deploy Core Infrastructure (Postgres + API + Ingress) to K8s
	@echo "Deploying Core Platform..."
	kubectl create ns api-gateway || true
	kubectl create ns data-services || true
	@$(MAKE) k8s-secrets
	@echo "Deploying Database (Namespace: data-services)..."
	kubectl apply -f platform/storage/operational-db/01-db-config.yaml
	kubectl apply -f platform/storage/operational-db/03-db-init.yaml
	kubectl apply -f platform/storage/operational-db/04-postgres.yaml
	@echo "Waiting for ops-postgres to be ready..."
	kubectl rollout status statefulset/ops-postgres -n data-services --timeout=120s
	@$(MAKE) k8s-pgbouncer
	@echo "Deploying Object Storage (Namespace: data-services)..."
	kubectl apply -f platform/storage/object-storage/
	@echo "Deploying Message Broker (Namespace: data-services)..."
	kubectl apply -k platform/foundation/integration/message-broker/
	@echo "Waiting for kafka-broker to be ready..."
	kubectl rollout status statefulset/kafka-broker -n data-services --timeout=$(ROLLOUT_SLOW)
	@echo "Deploying CDC - Debezium Connect (Namespace: data-services)..."
	@$(MAKE) k8s-cdc
	@$(MAKE) k8s-app-db-roles
	@echo "Deploying Data Warehouse - ClickHouse StatefulSet + Service (Namespace: data-services)..."
	kubectl apply -f platform/analytics/data-warehouse/01-clickhouse.yaml
	@echo "Waiting for clickhouse-server to be ready..."
	kubectl rollout status statefulset/clickhouse-server -n data-services --timeout=$(ROLLOUT_SLOW)
	@$(MAKE) k8s-shared-config
	@echo "Deploying API Gateway (Namespace: api-gateway)..."
	kubectl apply -k services/loan-api/deploy/api/
	kubectl apply -k services/loan-api/deploy/decision-recorder/
	@echo "Core Platform deployed."

k8s-kafka-topics: ## Ensure required Kafka topics are created
	@echo "Creating Kafka topics..."
	kubectl apply -f platform/foundation/integration/message-broker/04-kafka-init.yaml
	@echo "Waiting for topic creation job to complete..."
	kubectl wait --for=condition=complete job/kafka-create-topics -n data-services --timeout=120s
	@echo "Kafka topics verified."

k8s-streaming: build-flink k8s-kafka-topics ## Deploy Streaming Infrastructure (Flink + Query Services)
	@echo "Deploying Streaming Infrastructure..."
	kubectl apply -k services/stream-features/deploy/
	kubectl apply -k services/loan-api/deploy/consumers/
	@echo "Streaming Infrastructure deployed."
	@echo "  API: http://$$(minikube -p $(MINIKUBE_PROFILE) ip)/api/v1"
	@echo "  DB: ops-postgres.data-services.svc.cluster.local:5432"

k8s-load-dwh: ## Load CSV data into ClickHouse DWH (requires data/ folder with CSVs)
	@echo "Starting minikube mount for CSV data..."
	minikube -p $(MINIKUBE_PROFILE) mount $(PWD)/data:/mnt/data --uid 101 --gid 101 &
	@sleep 3
	@echo "Applying ClickHouse init Jobs..."
	kubectl delete job clickhouse-init-schema -n data-services 2>/dev/null || true
	kubectl delete job clickhouse-load-data -n data-services 2>/dev/null || true
	kubectl apply -f platform/analytics/data-warehouse/02-clickhouse-init.yaml
	@echo "Waiting for schema init..."
	kubectl wait --for=condition=complete job/clickhouse-init-schema -n data-services --timeout=120s
	@echo "Waiting for data loading (this may take a few minutes)..."
	kubectl wait --for=condition=complete job/clickhouse-load-data -n data-services --timeout=600s
	@echo "ClickHouse DWH data loaded!"
	@echo "Stopping minikube mount..."
	-pkill -f "minikube.*mount.*data:/mnt/data" 2>/dev/null || true
	@$(MAKE) k8s-dbt

k8s-dbt: ## Run dbt gold transformation (run after k8s-load-dwh completes)
	@echo "Deleting any previous dbt job..."
	kubectl delete job dbt-transform-gold -n data-services 2>/dev/null || true
	@echo "Applying dbt transformation job..."
	kubectl apply -k platform/analytics/data-warehouse/dbt/
	@echo "Waiting for dbt to complete (this may take a few minutes)..."
	kubectl wait --for=condition=complete job/dbt-transform-gold -n data-services --timeout=600s
	@echo "dbt gold transformation complete!"

k8s-parity-bureau: ## Compare the dbt bureau features with the Flink UDF on a sample of customers (fails on any difference)
	./scripts/parity/bureau_parity.sh

k8s-training-data-storage: ## Deploy training data storage (MinIO for versioned training datasets)
	@test -n "$(MINIO_ACCESS_KEY)" || (echo "MINIO_ACCESS_KEY is required. Copy .env.example to .env or export it." && exit 2)
	@test -n "$(MINIO_SECRET_KEY)" || (echo "MINIO_SECRET_KEY is required. Copy .env.example to .env or export it." && exit 2)
	@echo "Deploying training data storage..."
	kubectl create ns training-data || true
	@helm upgrade --install training-minio ./platform/ml/training-data-storage -n training-data \
		-f platform/ml/training-data-storage/minio.values.yaml \
		--set auth.rootUser="$(MINIO_ACCESS_KEY)" \
		--set auth.rootPassword="$(MINIO_SECRET_KEY)"
	@echo "Training data storage deployed (namespace: training-data)"
	@echo "Run 'make k8s-export-training-snapshot' to load data from ClickHouse into MinIO."

k8s-export-training-snapshot: ## Export training data from ClickHouse (k8s) to training MinIO for pipeline use
	@test -n "$(MINIO_ACCESS_KEY)" || (echo "MINIO_ACCESS_KEY is required. Copy .env.example to .env or export it." && exit 2)
	@test -n "$(MINIO_SECRET_KEY)" || (echo "MINIO_SECRET_KEY is required. Copy .env.example to .env or export it." && exit 2)
	@echo "Exporting loan_applications snapshot from ClickHouse -> training MinIO..."
	kubectl exec -n data-services clickhouse-server-0 -- clickhouse-client -q "\
SET s3_truncate_on_insert=1; \
INSERT INTO FUNCTION s3(\
'$(TRAINING_EXPORT_URL)/snapshots/ds=2025-09-19/loan_applications.csv',\
'$(TRAINING_EXPORT_ACCESS_KEY)','$(TRAINING_EXPORT_SECRET_KEY)','CSVWithNames') \
SELECT a.*, t.TARGET \
FROM application_mart.mart_application AS a \
INNER JOIN application_mart.mart_application_train AS t \
ON a.SK_ID_CURR = t.SK_ID_CURR"
	@echo "Snapshot exported to s3://training-data/snapshots/ds=2025-09-19/loan_applications.csv"

k8s-kubeflow: ## Deploy Kubeflow Pipelines for training orchestration
	@echo "Deploying Kubeflow Pipelines v2.14.3 (using local manifests)..."
	@echo "Installing cluster-scoped resources..."
	kubectl apply -k platform/ml/kubeflow/manifests/kustomize/cluster-scoped-resources
	@echo "Waiting for CRDs to be established..."
	kubectl wait --for condition=established --timeout=60s crd/applications.app.k8s.io
	@echo "Installing dev environment..."
	kubectl apply -k platform/ml/kubeflow/manifests/kustomize/env/dev
	@echo "Installing platform-agnostic components..."
	kubectl apply -k platform/ml/kubeflow/manifests/kustomize/env/platform-agnostic
	@echo "Patching MinIO deployment with valid image..."
	@kubectl patch deployment minio -n kubeflow --type='json' -p='[{"op": "replace", "path": "/spec/template/spec/containers/0/image", "value":"minio/minio:RELEASE.2024-01-01T16-36-33Z"}]' || true
	@echo "Removing GCP-specific proxy-agent (not needed for on-prem)..."
	@kubectl delete deployment proxy-agent -n kubeflow --ignore-not-found=true
	@echo "Waiting for Kubeflow Pipelines components to be ready (this may take several minutes)..."
	@echo "Kubeflow Pipelines deployed"
	@echo "Port-forward: kubectl port-forward -n kubeflow svc/ml-pipeline-ui 8080:80"

k8s-ray: ## Deploy Ray cluster for distributed hyperparameter tuning
	@echo "Deploying Ray cluster (1 head + 2 workers)..."
	kubectl create ns ray || true
	helm upgrade --install kuberay-operator ./platform/ml/kuberay-operator \
		-n ray -f platform/ml/kuberay-operator/values.yaml
	kubectl apply -f platform/ml/kuberay-operator/raycluster.yaml
	@echo "Ray cluster deployed (namespace: ray)"
	@echo "Check status: kubectl get raycluster -n ray"

k8s-model-registry: ## Deploy MLflow model registry with Postgres + MinIO backend
	@test -n "$(MINIO_ACCESS_KEY)" || (echo "MINIO_ACCESS_KEY is required. Copy .env.example to .env or export it." && exit 2)
	@test -n "$(MINIO_SECRET_KEY)" || (echo "MINIO_SECRET_KEY is required. Copy .env.example to .env or export it." && exit 2)
	@echo "Deploying MLflow model registry..."
	kubectl create ns model-registry || true
	@helm upgrade --install minio platform/ml/model-registry/minio -n model-registry \
		-f platform/ml/model-registry/minio/values.internal.yaml \
		--set auth.rootUser="$(MINIO_ACCESS_KEY)" \
		--set auth.rootPassword="$(MINIO_SECRET_KEY)"
	@helm upgrade --install mlflow ./platform/ml/model-registry/ -n model-registry \
		-f platform/ml/model-registry/values.internal.yaml \
		--set artifactRoot.s3.awsAccessKeyId="$(MINIO_ACCESS_KEY)" \
		--set artifactRoot.s3.awsSecretAccessKey="$(MINIO_SECRET_KEY)"
	@echo "MLflow registry deployed (namespace: model-registry)"
	@echo "Port-forward: kubectl port-forward -n model-registry svc/mlflow 5000:5000"

k8s-knative-serving: ## Install Knative Serving v1.13.1 (from vendored manifests)
	@echo "Installing Knative Serving v1.13.1..."
	kubectl apply -f platform/ml/knative/vendor/serving/v1.13.1-serving-crds.yaml
	kubectl wait --for=condition=Established --all --timeout=300s crd
	kubectl apply -f platform/ml/knative/vendor/serving/v1.13.1-serving-core.yaml
	kubectl wait --for=condition=available --timeout=300s deployment/controller -n knative-serving
	kubectl wait --for=condition=available --timeout=300s deployment/activator -n knative-serving
	@echo "Installing net-kourier networking layer..."
	kubectl apply -f platform/ml/knative/vendor/serving/v1.13.0-kourier.yaml
	kubectl wait --for=condition=available --timeout=300s deployment/webhook -n knative-serving
	kubectl patch configmap/config-network --namespace knative-serving --type merge --patch '{"data":{"ingress-class":"kourier.ingress.networking.knative.dev"}}'
	kubectl wait --for=condition=available --timeout=300s deployment/net-kourier-controller -n knative-serving
	kubectl wait --for=condition=available --timeout=300s deployment/3scale-kourier-gateway -n kourier-system
	@echo "Knative Serving installed with Kourier networking"

k8s-knative-eventing: ## Install Knative Eventing v1.13.7 (from vendored manifests)
	@echo "Installing Knative Eventing v1.13.7..."
	kubectl apply -f platform/ml/knative/vendor/eventing/v1.13.7-eventing-crds.yaml
	kubectl wait --for=condition=Established --all --timeout=300s crd
	kubectl apply -f platform/ml/knative/vendor/eventing/v1.13.7-eventing-core.yaml
	kubectl wait --for=condition=available --timeout=300s deployment/eventing-controller -n knative-eventing
	@echo "Knative Eventing installed"

k8s-knative-kafka: ## Install Knative Kafka Source/Sink v1.13.6 (from vendored manifests)
	@echo "Installing Knative Kafka components v1.13.6..."
	kubectl apply -f platform/ml/knative/vendor/kafka/v1.13.6-eventing-kafka-controller.yaml
	kubectl apply -f platform/ml/knative/vendor/kafka/v1.13.6-eventing-kafka-source.yaml
	kubectl apply -f platform/ml/knative/vendor/kafka/v1.13.6-eventing-kafka-sink.yaml
	kubectl apply -f platform/ml/knative/vendor/kafka/v1.13.6-eventing-kafka-channel.yaml
	kubectl wait --for=condition=available --timeout=300s deployment/kafka-controller -n knative-eventing
	kubectl wait --for=condition=available --timeout=300s deployment/kafka-channel-receiver -n knative-eventing
	@echo "Patching KafkaChannel bootstrap servers..."
	kubectl patch configmap kafka-channel-config -n knative-eventing \
		--type merge -p '{"data":{"bootstrap.servers":"$(KAFKA_BOOTSTRAP_SERVERS)"}}'
	@echo "Knative Kafka Source/Sink installed"

k8s-knative-stack: k8s-knative-serving k8s-knative-eventing k8s-knative-kafka ## Install complete Knative stack
	@echo "Applying Knative configuration..."
	sed 's#<set-via-KAFKA_BOOTSTRAP_SERVERS>#$(KAFKA_BOOTSTRAP_SERVERS)#' platform/ml/knative/serving-config.yaml | kubectl apply -f -
	@echo "Knative stack installed (Serving + Eventing + Kafka)"

k8s-scoring-pipeline: ## Deploy scoring event pipeline (Sequence + KafkaSource + KafkaSinks)
	@echo "Deploying scoring pipeline..."
	kubectl apply -k services/scoring/deploy/
	@echo "Scoring pipeline deployed (KafkaSource → Sequence → InferenceService → KafkaSink)"

k8s-knative-complete: k8s-knative-stack k8s-kserve k8s-scoring-pipeline ## Complete Knative stack deployment
	@echo "Verifying Knative Serving is ready..."
	kubectl wait --for=condition=available --timeout=300s deployment/controller -n knative-serving
	kubectl wait --for=condition=available --timeout=300s deployment/webhook -n knative-serving
	kubectl wait --for=condition=available --timeout=300s deployment/activator -n knative-serving
	@echo "Deploying RBAC for KafkaSource..."
	kubectl apply -f platform/ml/knative/kafka-rbac.yaml
	@echo "Enabling Knative addressable resolver in KServe..."
	cd platform/ml/kserve/kserve-main && helm upgrade kserve . -n kserve --reuse-values --set kserve.controller.knativeAddressableResolver.enabled=true
	@echo "Restarting KServe controller to detect Knative Serving..."
	kubectl rollout restart deployment/kserve-controller-manager -n kserve
	kubectl wait --for=condition=available --timeout=120s deployment/kserve-controller-manager -n kserve
	@echo "Knative Eventing stack ready for model deployment"
	@echo ""
	@echo "Next steps:"
	@echo "  1. make k8s-model-serving k8s-model-buckets k8s-triton k8s-promoter"
	@echo "  2. Set the champion alias in MLflow; the promoter loads and gates the version"
	@echo "  3. Monitor: kubectl logs -n model-serving deployment/promoter -f"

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

k8s-kserve: k8s-cert-manager ## Deploy KServe for model serving infrastructure
	@echo "Deploying KServe (CRDs + main components)..."
	kubectl create ns kserve || true
	@echo "Installing KServe standard components..."
	kubectl apply -f platform/ml/kserve/standard-install.yaml
	@echo ""
	@echo "Installing KServe CRDs..."
	helm upgrade --install kserve-crd platform/ml/kserve/kserve-crd -n kserve
	@echo "Waiting for CRDs to be established..."
	kubectl wait --for=condition=established --timeout=120s crd/inferenceservices.serving.kserve.io crd/clusterservingruntimes.serving.kserve.io
	@echo ""
	@echo "Installing KServe main components (creates Certificate and Issuer)..."
	@if ! kubectl get deployment/kserve-controller-manager -n kserve >/dev/null 2>&1; then \
		helm upgrade --install kserve platform/ml/kserve/kserve-main -n kserve \
			--set kserve.controller.knativeAddressableResolver.enabled=true \
			--set kserve.servingruntime.install=false; \
	fi
	kubectl wait --for=condition=ready --timeout=120s certificate/serving-cert -n kserve
	kubectl rollout status deployment/kserve-controller-manager -n kserve --timeout=300s
	kubectl wait --for=jsonpath='{.webhooks[0].clientConfig.caBundle}' --timeout=120s \
		validatingwebhookconfiguration/clusterservingruntime.serving.kserve.io
	@echo "Installing serving runtimes after the KServe webhook is ready..."
	helm upgrade kserve platform/ml/kserve/kserve-main -n kserve --reuse-values \
		--set kserve.controller.knativeAddressableResolver.enabled=true --set kserve.servingruntime.install=true
	kubectl rollout status deployment/kserve-controller-manager -n kserve --timeout=120s
	@echo "Configuring Kafka DNS resolution for scoring pods..."
	kubectl apply -f platform/ml/kserve/kafka-broker-service.yaml
	@echo "KServe deployed (namespace: kserve)"

k8s-model-serving: ## Deploy the serving object store (MinIO); Triton and the promoter have their own targets
	@test -n "$(MINIO_ACCESS_KEY)" || (echo "MINIO_ACCESS_KEY is required. Copy .env.example to .env or export it." && exit 2)
	@test -n "$(MINIO_SECRET_KEY)" || (echo "MINIO_SECRET_KEY is required. Copy .env.example to .env or export it." && exit 2)
	@echo "Deploying model serving storage..."
	kubectl create ns model-serving || true
	@$(MAKE) k8s-shared-config
	@kubectl create secret generic model-serving-minio-credentials -n model-serving --from-literal=AWS_ACCESS_KEY_ID="$(MINIO_ACCESS_KEY)" --from-literal=AWS_SECRET_ACCESS_KEY="$(MINIO_SECRET_KEY)" --dry-run=client -o yaml | kubectl apply -f -
	@cd platform/ml/model-serving/bundle-storage && \
		helm upgrade --install serving-minio . -n model-serving -f values.internal.yaml --set auth.rootUser="$(MINIO_ACCESS_KEY)" --set auth.rootPassword="$(MINIO_SECRET_KEY)"
	@echo "Model serving storage deployed (namespace: model-serving)"

# ─── Serving: Triton, the promoter, the model buckets ──────────────────────────
build-triton: ## Check the FIL-only Triton image exists in the Minikube daemon (compose it from the r26.10 server repo if not)
	@eval $$(minikube -p $(MINIKUBE_PROFILE) docker-env) && \
	if docker image inspect $(TRITON_IMAGE) >/dev/null 2>&1; then echo "$(TRITON_IMAGE) is present"; \
	else echo "$(TRITON_IMAGE) is missing. Compose it: git clone -b r26.10 https://github.com/triton-inference-server/server && cd server && python compose.py --backend fil --container-version 26.10 --output-name $(TRITON_IMAGE)" >&2; exit 2; fi

build-promoter: ## Build the promoter image into the Minikube daemon (tags: git short sha and IMAGE_TAG)
	@eval $$(minikube -p $(MINIKUBE_PROFILE) docker-env) && \
	docker build -f services/model-lifecycle/promoter/Dockerfile -t crs/promoter:$(GIT_SHA) -t crs/promoter:$(IMAGE_TAG) .
	@echo "crs/promoter:$(GIT_SHA) built"

.PHONY: check-production-policy
check-production-policy: ## Validate the checked-in production policy with scoring's startup gate
	PYTHONPATH=services $(PYTHON) -m scoring.policy

build-scoring: $(if $(filter prod,$(ENV)),check-production-policy) ## Build the scoring service image into the Minikube daemon
	@eval $$(minikube -p $(MINIKUBE_PROFILE) docker-env) && \
	docker build -f services/scoring/Dockerfile -t dev.local/crs/scoring:$(GIT_SHA) -t dev.local/crs/scoring:$(IMAGE_TAG) .

k8s-model-buckets: ## Create the triton-models and model-bundles buckets, their users and Secrets, plus the feast-registry reader and writer (keys from env, never printed)
	@test -n "$(MINIO_ACCESS_KEY)" || (echo "MINIO_ACCESS_KEY is required (see .env.example)" >&2 && exit 2)
	@test -n "$(TRITON_READER_ACCESS_KEY)" -a -n "$(TRITON_READER_SECRET_KEY)" || (echo "TRITON_READER_ACCESS_KEY and TRITON_READER_SECRET_KEY are required" >&2 && exit 2)
	@test -n "$(BUNDLE_READER_ACCESS_KEY)" -a -n "$(BUNDLE_READER_SECRET_KEY)" || (echo "BUNDLE_READER_ACCESS_KEY and BUNDLE_READER_SECRET_KEY are required" >&2 && exit 2)
	@test -n "$(PROMOTER_WRITER_ACCESS_KEY)" -a -n "$(PROMOTER_WRITER_SECRET_KEY)" || (echo "PROMOTER_WRITER_ACCESS_KEY and PROMOTER_WRITER_SECRET_KEY are required" >&2 && exit 2)
	@test -n "$(FEAST_READER_ACCESS_KEY)" -a -n "$(FEAST_READER_SECRET_KEY)" || (echo "FEAST_READER_ACCESS_KEY and FEAST_READER_SECRET_KEY are required" >&2 && exit 2)
	@test -n "$(FEAST_WRITER_ACCESS_KEY)" -a -n "$(FEAST_WRITER_SECRET_KEY)" || (echo "FEAST_WRITER_ACCESS_KEY and FEAST_WRITER_SECRET_KEY are required" >&2 && exit 2)
	@kubectl create ns kserve --dry-run=client -o yaml | kubectl apply -f - >/dev/null
	@kubectl create ns feature-registry --dry-run=client -o yaml | kubectl apply -f - >/dev/null
	@{ printf "TR_AK='%s'\nTR_SK='%s'\nBR_AK='%s'\nBR_SK='%s'\nPW_AK='%s'\nPW_SK='%s'\nFR_AK='%s'\nFR_SK='%s'\nFW_AK='%s'\nFW_SK='%s'\n" "$$TRITON_READER_ACCESS_KEY" "$$TRITON_READER_SECRET_KEY" "$$BUNDLE_READER_ACCESS_KEY" "$$BUNDLE_READER_SECRET_KEY" "$$PROMOTER_WRITER_ACCESS_KEY" "$$PROMOTER_WRITER_SECRET_KEY" "$$FEAST_READER_ACCESS_KEY" "$$FEAST_READER_SECRET_KEY" "$$FEAST_WRITER_ACCESS_KEY" "$$FEAST_WRITER_SECRET_KEY"; cat platform/ml/model-serving/provision-buckets.sh; } | kubectl exec -i -n model-serving deploy/serving-minio -- sh
	@kubectl create secret generic triton-models-reader -n model-serving --from-literal=AWS_ACCESS_KEY_ID="$$TRITON_READER_ACCESS_KEY" --from-literal=AWS_SECRET_ACCESS_KEY="$$TRITON_READER_SECRET_KEY" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
	@kubectl create secret generic promoter-storage-writer -n model-serving --from-literal=AWS_ACCESS_KEY_ID="$$PROMOTER_WRITER_ACCESS_KEY" --from-literal=AWS_SECRET_ACCESS_KEY="$$PROMOTER_WRITER_SECRET_KEY" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
	@kubectl create secret generic model-bundles-reader -n kserve --from-literal=AWS_ACCESS_KEY_ID="$$BUNDLE_READER_ACCESS_KEY" --from-literal=AWS_SECRET_ACCESS_KEY="$$BUNDLE_READER_SECRET_KEY" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
	@kubectl create secret generic feast-registry-reader -n kserve --from-literal=AWS_ACCESS_KEY_ID="$$FEAST_READER_ACCESS_KEY" --from-literal=AWS_SECRET_ACCESS_KEY="$$FEAST_READER_SECRET_KEY" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
	@kubectl create secret generic feast-registry-writer -n feature-registry --from-literal=AWS_ACCESS_KEY_ID="$$FEAST_WRITER_ACCESS_KEY" --from-literal=AWS_SECRET_ACCESS_KEY="$$FEAST_WRITER_SECRET_KEY" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
	@echo "Buckets feast-registry, triton-models and model-bundles, five users and five Secrets are in place"

k8s-triton: ## Deploy Triton (TRITON_DEVICE=gpu|cpu)
	@test "$(TRITON_DEVICE)" = gpu -o "$(TRITON_DEVICE)" = cpu || (echo "TRITON_DEVICE must be gpu or cpu" >&2 && exit 2)
	@$(MAKE) k8s-shared-config
	kubectl apply -k platform/ml/triton$(if $(filter cpu,$(TRITON_DEVICE)),/cpu,)
	kubectl -n model-serving rollout status deploy/triton --timeout=600s

k8s-promoter: ## Deploy the promoter; it writes the scoring routing ConfigMap in kserve (TRITON_DEVICE=gpu|cpu, must match k8s-triton)
	@test "$(TRITON_DEVICE)" = gpu -o "$(TRITON_DEVICE)" = cpu || (echo "TRITON_DEVICE must be gpu or cpu" >&2 && exit 2)
	@$(MAKE) k8s-shared-config
	kubectl apply -k services/model-lifecycle/promoter/deploy/kserve-rbac/
	kubectl kustomize services/model-lifecycle/promoter/deploy/ | sed 's#<set-via-TRITON_DEVICE>#$(TRITON_DEVICE)#' | kubectl apply -f -
	kubectl -n model-serving rollout status deploy/promoter --timeout=300s

k8s-scoring: ## Deploy the scoring service (one Knative Service; the Sequence points at it)
	kubectl apply -k services/scoring/deploy/

build-model-monitoring: ## Build the model monitoring job image into the Minikube daemon
	@eval $$(minikube -p $(MINIKUBE_PROFILE) docker-env) && \
	docker build -f services/model-lifecycle/monitoring/Dockerfile -t crs/model-monitoring:$(GIT_SHA) -t crs/model-monitoring:$(IMAGE_TAG) .

k8s-monitoring-clickhouse-user: ## Create the read-only ClickHouse user for the monitoring job (password from MONITORING_CH_PASSWORD; only its sha256 reaches ClickHouse)
	@test -n "$$MONITORING_CH_PASSWORD" || (echo "MONITORING_CH_PASSWORD is required" >&2 && exit 2)
	@hash=$$(printf '%s' "$$MONITORING_CH_PASSWORD" | $(PYTHON) -c 'import hashlib,sys; print(hashlib.sha256(sys.stdin.read().encode()).hexdigest())') && \
	(kubectl get cm clickhouse-extra-users -n data-services >/dev/null 2>&1 || kubectl create cm clickhouse-extra-users -n data-services >/dev/null) && \
	HASH="$$hash" $(PYTHON) -c 'import json,os; x="<clickhouse><profiles><monitoring_readonly><readonly>1</readonly></monitoring_readonly></profiles><users><monitoring_reader><password_sha256_hex>"+os.environ["HASH"]+"</password_sha256_hex><networks><ip>10.0.0.0/8</ip></networks><profile>monitoring_readonly</profile><quota>default</quota><grants><query>GRANT SELECT ON application_mart.*</query></grants></monitoring_reader></users></clickhouse>"; print(json.dumps({"data": {"monitoring.xml": x}}))' | \
	  kubectl patch cm clickhouse-extra-users -n data-services --type=merge --patch-file=/dev/stdin >/dev/null  # merges its key: other users (superset_bi, model_monitoring_writer) stay
	@kubectl create ns kserve --dry-run=client -o yaml | kubectl apply -f - >/dev/null
	@kubectl create secret generic monitoring-clickhouse-reader -n kserve --from-literal=CLICKHOUSE_USER=monitoring_reader --from-literal=CLICKHOUSE_PASSWORD="$$MONITORING_CH_PASSWORD" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
	@echo "ClickHouse user monitoring_reader (read-only on application_mart) and Secret monitoring-clickhouse-reader are in place"

k8s-model-monitoring: ## Deploy the daily model monitoring CronJob (PSI, CSI, shadow comparison, decision mix)
	kubectl apply -k platform/foundation/observability/monitoring/model-drift/
	kubectl apply -k services/model-lifecycle/monitoring/deploy-lab/

k8s-feature-registry: build-feast-repo ## Deploy Feast feature registry + Redis online store
	@echo "Deploying Feast feature registry..."
	kubectl create ns feature-registry || true
	kubectl apply -k ./services/feature-store/deploy/
	@echo "Feast feature registry deployed (namespace: feature-registry)"

GRAFANA_ENV_FILE ?= $(HOME)/crs-lab-grafana.env

k8s-monitoring: ## Deploy Prometheus + Grafana monitoring stack (Grafana admin password generated into Secret grafana-admin and GRAFANA_ENV_FILE, never printed)
	@echo "Deploying monitoring stack (Prometheus + Grafana)..."
	kubectl create namespace monitoring || true
	@if ! kubectl get secret grafana-admin -n monitoring >/dev/null 2>&1; then \
	  umask 077; p=$$(openssl rand -hex 18); \
	  printf 'export GRAFANA_ADMIN_USER=admin\nexport GRAFANA_ADMIN_PASSWORD=%s\n' "$$p" > "$(GRAFANA_ENV_FILE)"; chmod 600 "$(GRAFANA_ENV_FILE)"; \
	  kubectl create secret generic grafana-admin -n monitoring --from-literal=admin-user=admin --from-literal=admin-password="$$p" >/dev/null; \
	  echo "Secret grafana-admin created; credentials written to $(GRAFANA_ENV_FILE) (mode 600)"; \
	else echo "Secret grafana-admin already exists (kept)"; fi
	cd platform/foundation/observability/monitoring && \
		helm upgrade --install kube-prometheus-stack ./kube-prometheus-stack \
		-n monitoring \
		-f kube-prometheus-stack/values.custom.yaml
	kubectl apply -f platform/foundation/observability/monitoring/dashboards/
	kubectl apply -k platform/foundation/observability/monitoring/monitors/
	@echo "Monitoring stack deployed (namespace: monitoring)"
	@echo "Port-forward Grafana: kubectl port-forward -n monitoring svc/kube-prometheus-stack-grafana 3000:80"
	@echo "Grafana login: user and password are in $(GRAFANA_ENV_FILE) (source it; the password is not printed)"
	@echo "Port-forward Prometheus: kubectl port-forward -n monitoring svc/kube-prometheus-stack-prometheus 9090:9090"

k8s-tracing: ## Deploy Jaeger all-in-one and expose OTLP gRPC/HTTP plus the trace UI
	kubectl create namespace observability --dry-run=client -o yaml | kubectl apply -f -
	cd platform/foundation/observability/tracing/jaeger && \
		helm upgrade --install jaeger . -n observability -f values.custom.yaml
	kubectl apply -f platform/foundation/observability/tracing/jaeger-nodeport-services.yaml
	@echo "Jaeger deployed (namespace: observability)"
	@echo "Trace UI: http://localhost:30686 (via Minikube NodePort)"

k8s-network-policies: ## Refuse ingress from unlisted namespaces to identity, api-gateway, data-services, feature-registry (after those exist)
	kubectl apply -f platform/foundation/network-policies/ingress-allow-list.yaml

k8s-alerting: ## Deploy the alert rules, their routing and kafka-exporter (needs k8s-monitoring and Kafka)
	kubectl apply -k platform/foundation/observability/monitoring/rules/
	kubectl apply -k platform/foundation/observability/monitoring/kafka-exporter/
	kubectl apply -k platform/foundation/observability/monitoring/alert-routing/

k8s-discord-webhook: ## Store the Discord alert webhook (export DISCORD_WEBHOOK_URL, optional DISCORD_MENTION="<@&role-id>") and restart the receiver
	@test -n "$$DISCORD_WEBHOOK_URL" || (echo "DISCORD_WEBHOOK_URL is required (a Discord channel webhook URL)." && exit 2)
	@printf '%s' "$$DISCORD_WEBHOOK_URL" > $${TMPDIR:-/tmp}/.crs-discord-url && \
	 printf '%s' "$$DISCORD_MENTION" > $${TMPDIR:-/tmp}/.crs-discord-mention && \
	 kubectl -n monitoring create secret generic drift-discord --from-file=url=$${TMPDIR:-/tmp}/.crs-discord-url --from-file=mention=$${TMPDIR:-/tmp}/.crs-discord-mention --dry-run=client -o yaml | kubectl apply -f - ; \
	 rc=$$?; rm -f $${TMPDIR:-/tmp}/.crs-discord-url $${TMPDIR:-/tmp}/.crs-discord-mention; test $$rc -eq 0
	kubectl -n monitoring rollout restart deployment/drift-receiver
	kubectl -n monitoring rollout status deployment/drift-receiver --timeout=60s

k8s-observability: k8s-monitoring k8s-tracing k8s-logging k8s-alerting ## Deploy the lab logging, metrics and trace backends and alerting
	@echo "Observability backends deployed. Application services export OTLP traces to Jaeger."

k8s-pgbouncer: ## Deploy PgBouncer connection pooler in front of ops-postgres
	@test -n "$(OPS_DB_PASSWORD)" || (echo "OPS_DB_PASSWORD is required. Copy .env.example to .env or export it." && exit 2)
	@echo "Deploying PgBouncer..."
	@OPS_DB_PASSWORD="$(OPS_DB_PASSWORD)" OPS_DB_HOST_ENDPOINT="$(OPS_DB_HOST_ENDPOINT)" $(PYTHON) -c 'import hashlib, os, pathlib; password = os.environ["OPS_DB_PASSWORD"]; digest = "md5" + hashlib.md5((password + "ops_admin").encode()).hexdigest(); template = pathlib.Path("platform/storage/operational-db/05-pgbouncer-config.yaml.template").read_text(); print(template.replace("<set-via-OPS_DB_PASSWORD>", password).replace("<set-via-OPS_DB_PASSWORD_MD5>", digest).replace("<set-via-OPS_DB_HOST>", os.environ["OPS_DB_HOST_ENDPOINT"]))' | kubectl apply -f -
	kubectl apply -f platform/storage/operational-db/06-pgbouncer.yaml
	@echo "Waiting for PgBouncer to be ready..."
	kubectl rollout status deployment/ops-pgbouncer -n data-services --timeout=120s
	@echo "PgBouncer deployed (ops-pgbouncer.data-services:6432)"
	@echo "Port-forward: kubectl port-forward -n data-services svc/ops-pgbouncer 6432:6432"

k8s-logging: ## Deploy ECK logging stack (Elasticsearch + Kibana + Filebeat)
	@echo "Deploying ECK logging stack..."
	kubectl create namespace logging --dry-run=client -o yaml | kubectl apply -f -
	@echo "Installing ECK Operator..."
	cd platform/foundation/observability/logging/eck-stack && \
		helm upgrade --install elastic-operator ./eck-operator -n logging --create-namespace
	kubectl rollout status statefulset/elastic-operator -n logging --timeout=180s
	@echo "Installing Elasticsearch and Kibana..."
	cd platform/foundation/observability/logging/eck-stack && \
		helm upgrade --install elastic-stack ./eck-stack -n logging -f eck-values.custom.yaml
	kubectl wait --for=jsonpath='{.status.phase}'=Ready elasticsearch/elasticsearch -n logging --timeout=300s
	@echo "Deploying Filebeat..."
	kubectl apply -f platform/foundation/observability/logging/eck-stack/filebeat-manifest.yaml
	kubectl wait --for=create pod -l beat.k8s.elastic.co/name=filebeat -n logging --timeout=180s
	kubectl wait --for=condition=Ready pod -l beat.k8s.elastic.co/name=filebeat -n logging --timeout=180s
	@echo "ECK logging stack deployed (namespace: logging)"
	@echo "Port-forward Kibana: kubectl port-forward -n logging svc/elastic-stack-eck-kibana-kb-http 5601:5601"
	@echo "Default password: kubectl get secret elasticsearch-es-elastic-user -n logging -o=jsonpath='{.data.elastic}' | base64 -d"

.PHONY: k8s-external-secrets k8s-transport-ca
k8s-external-secrets: ## Install External Secrets Operator (pinned v2.15.0), the AWS Secrets Manager store and the ExternalSecrets (needs Secret external-secrets/aws-credentials; not part of any other target)
	kubectl apply --server-side -k platform/foundation/external-secrets/
	kubectl wait --for=condition=established --timeout=120s crd/clustersecretstores.external-secrets.io crd/externalsecrets.external-secrets.io
	kubectl rollout status deployment/external-secrets -n external-secrets --timeout=180s
	kubectl rollout status deployment/external-secrets-webhook -n external-secrets --timeout=180s
	for ns in data-services api-gateway feature-registry model-serving kserve portals identity; do kubectl create ns $$ns --dry-run=client -o yaml | kubectl apply -f -; done
	kubectl apply -k platform/foundation/external-secrets/stores/
	kubectl apply -k platform/foundation/external-secrets/secret-mappings/

k8s-transport-ca: ## Publish the internal CA certificate as the kafka-ca and redis-ca ConfigMaps that clients mount (needs make k8s-certificates)
	@ca="$$(kubectl get secret crs-internal-ca-root -n cert-manager -o jsonpath='{.data.tls\.crt}' | base64 -d)" && test -n "$$ca" && \
	for pair in data-services:kafka-ca api-gateway:kafka-ca feature-registry:kafka-ca feature-registry:redis-ca; do \
		kubectl create configmap $${pair##*:} -n $${pair%%:*} --from-literal=ca.crt="$$ca" --dry-run=client -o yaml | kubectl apply -f - ; \
	done

# ---- Target eks-oss (platform/targets/eks-oss, infra/terraform/targets/eks-oss) ----
# ENV=test: Minikube plus the AWS Emulator (state in EMULATOR_STATE_DIR on the lab). ENV=prod: real AWS (not run from here yet).
ENV ?= test
EKS_OSS := platform/targets/eks-oss
EKS_OSS_TF := infra/terraform/targets/eks-oss
EMULATOR_STATE_DIR ?= $(HOME)/crs-logs/p0/emulator-home/9297
# The CPU variant of Triton: the same patch as platform/ml/triton/cpu (no GPU limit), as a variable because of its commas.
TRITON_CPU_PATCH := [{"op":"remove","path":"/spec/template/spec/containers/0/resources/limits/nvidia.com~1gpu"}]
# KEY=VALUE files that put_secrets.py reads (the process environment fills the rest).
EKS_OSS_ENV_FILES ?= $(wildcard $(HOME)/crs-lab.env $(HOME)/crs-serving.env)

target-eks-oss-render: ## Terraform outputs of target eks-oss -> kustomize inputs in platform/targets/eks-oss/rendered (ENV=test|prod)
	cd $(EKS_OSS_TF) && terraform output -json | $(PYTHON) render_outputs.py --env $(ENV) --out-dir $(CURDIR)/$(EKS_OSS)/rendered

target-eks-oss-put-secrets: ## Write the Secrets Manager values from the env files (dry run unless APPLY=1; object-storage keys are the MinIO keys from the env files)
	AWS_ENDPOINT_URL="$${AWS_ENDPOINT_URL:-https://192.168.49.50:9297}" AWS_CA_BUNDLE="$${AWS_CA_BUNDLE:-$(EMULATOR_STATE_DIR)/ca.pem}" \
	AWS_SHARED_CREDENTIALS_FILE="$${AWS_SHARED_CREDENTIALS_FILE:-$(EMULATOR_STATE_DIR)/emulator_credentials}" \
	$(PYTHON) $(EKS_OSS_TF)/put_secrets.py $(foreach f,$(EKS_OSS_ENV_FILES),--env-file $(f)) \
	$(if $(APPLY),--apply)

k8s-target-eks-oss-eso: ## External Secrets Operator, the store and the ExternalSecrets for target eks-oss (needs Kubernetes 1.30 or newer for the v2.15.0 CRDs)
	@echo "-- External Secrets Operator, stores, mappings"
	kubectl kustomize $(EKS_OSS)/external-secrets-$(ENV) | kubectl apply --server-side --force-conflicts -f -
	kubectl wait --for=condition=established --timeout=120s crd/clustersecretstores.external-secrets.io crd/externalsecrets.external-secrets.io
	kubectl rollout status deployment/external-secrets -n external-secrets --timeout=180s
	kubectl rollout status deployment/external-secrets-webhook -n external-secrets --timeout=180s
	for ns in data-services api-gateway feature-registry model-serving kserve portals identity; do kubectl create ns $$ns --dry-run=client -o yaml | kubectl apply -f - ; done
	kubectl apply -k $(if $(filter prod,$(ENV)),$(EKS_OSS)/stores-prod,platform/foundation/external-secrets/stores)
	kubectl apply -k $(if $(filter prod,$(ENV)),$(EKS_OSS)/secret-mappings-prod,platform/foundation/external-secrets/secret-mappings)

k8s-target-eks-oss: $(if $(filter prod,$(ENV)),check-production-policy) ## Apply target eks-oss on top of the running stack (ENV=test|prod; run target-eks-oss-render and put-secrets first; SKIP_ESO=1 skips the operator)
	@test -f $(EKS_OSS)/rendered/target-config.env || (echo "run: make target-eks-oss-render ENV=$(ENV)" >&2 && exit 2)
	@test "$(TRITON_DEVICE)" = gpu -o "$(TRITON_DEVICE)" = cpu || (echo "TRITON_DEVICE must be gpu or cpu" >&2 && exit 2)
	$(if $(filter test,$(ENV)),EMULATOR_STATE_DIR=$(EMULATOR_STATE_DIR) bash $(EKS_OSS)/scripts/emulator-prepare.sh)
	$(if $(SKIP_ESO),@echo "-- External Secrets Operator skipped (SKIP_ESO set)",$(MAKE) k8s-target-eks-oss-eso ENV=$(ENV))
	@echo "-- S3 endpoints and egress"
	kubectl kustomize $(EKS_OSS)/shared-config | kubectl apply -f -
	kubectl apply -k $(EKS_OSS)/egress-$(ENV)
	@echo "-- services"
	kubectl kustomize $(EKS_OSS)/triton/$(ENV) | kubectl apply -f -
	$(if $(filter cpu,$(TRITON_DEVICE)),kubectl -n model-serving patch deploy triton --type=json -p '$(TRITON_CPU_PATCH)')
	$(if $(filter test,$(ENV)),kubectl -n model-serving patch deploy triton --type=json -p '$(TRITON_LAB_PATCH)')
	kubectl kustomize $(EKS_OSS)/promoter/$(ENV) | sed 's#<set-via-TRITON_DEVICE>#$(TRITON_DEVICE)#' | kubectl apply -f -
	kubectl kustomize $(EKS_OSS)/scoring/$(ENV) | kubectl apply -f -
	kubectl kustomize $(EKS_OSS)/monitoring/$(ENV) | kubectl apply -f -
	kubectl kustomize $(EKS_OSS)/feast/$(ENV) | kubectl apply -f -
	kubectl kustomize $(EKS_OSS)/api/$(ENV) | kubectl apply -f -
	$(if $(filter prod,$(ENV)),kubectl apply -k $(EKS_OSS)/gp3-default && kubectl apply -k $(EKS_OSS)/ingress-nlb && kubectl kustomize $(EKS_OSS)/flink | kubectl apply -f - && kubectl kustomize $(EKS_OSS)/consumers/prod | kubectl apply -f - && kubectl kustomize $(EKS_OSS)/decision-recorder/prod | kubectl apply -f -)
	# prod: the Knative KafkaChannel talks to the TLS + SCRAM broker (messaging/prod is applied with the broker, before this); the monitoring job's CA is the Secret kafka-ca-bundle (ExternalSecret), so k8s-transport-ca needs no kserve entry
	$(if $(filter prod,$(ENV)),kubectl apply -k $(EKS_OSS)/knative-channel-prod)
	@echo "-- restart the pods that read the endpoints at start"
	kubectl -n model-serving rollout restart deploy/triton deploy/promoter
	kubectl -n feature-registry rollout restart deploy/feast-stream
	kubectl -n api-gateway rollout restart deploy/api-service
	kubectl -n model-serving rollout status deploy/triton --timeout=600s
	kubectl -n model-serving rollout status deploy/promoter --timeout=300s
	kubectl -n api-gateway rollout status deploy/api-service --timeout=300s
