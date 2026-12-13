# Lab operations: memory slimming, the lab Triton request, ingress options, emulator restore. Runbook: docs/03-handoff/test-env-runbook.md

# Memory request of the lab Triton; platform/ml/triton/overlays/lab* carry the same value (a test checks they agree).
TRITON_LAB_MEMORY_REQUEST := 768Mi
TRITON_LAB_PATCH := [{"op":"replace","path":"/spec/template/spec/containers/0/resources/requests/memory","value":"$(TRITON_LAB_MEMORY_REQUEST)"}]

.PHONY: lab-slim
lab-slim: ## Lab: scale kafka-ui, MinIO consoles, Jaeger, Kibana to 0 (replicas recorded in kube-system/lab-slim-state; LAB_SLIM_KEEP="jaeger kibana" keeps some)
	@bash scripts/lab/slim.sh slim

.PHONY: lab-full
lab-full: ## Lab: scale back what lab-slim stopped, to the recorded replicas
	@bash scripts/lab/slim.sh full

.PHONY: lab-status
lab-status: ## Lab: candidates of lab-slim with current and recorded replicas
	@bash scripts/lab/slim.sh list

.PHONY: k8s-ingress-config
k8s-ingress-config: ## Lab: ingress-nginx answers 429 (not 503) when a rate limit trips (limit-req/limit-conn status code)
	kubectl apply -k platform/foundation/ingress-nginx

.PHONY: k8s-triton-lab
k8s-triton-lab: ## Lab: Triton with the 768Mi memory request (TRITON_DEVICE=gpu|cpu), from the lab overlays
	@test "$(TRITON_DEVICE)" = gpu -o "$(TRITON_DEVICE)" = cpu || (echo "TRITON_DEVICE must be gpu or cpu" >&2 && exit 2)
	kubectl apply -k platform/ml/triton/overlays/lab$(if $(filter cpu,$(TRITON_DEVICE)),-cpu,)
	kubectl -n model-serving rollout status deploy/triton --timeout=600s

.PHONY: lab-emulator-restore
lab-emulator-restore: ## Lab: after a reboot the AWS Emulator is empty with a new CA: KMS, secrets, CA ConfigMaps, ESO sync, pod restarts (DRY_RUN=1 lists the steps)
	@DRY_RUN=$(DRY_RUN) PYTHON="$(PYTHON)" bash scripts/lab/emulator_restore.sh

.PHONY: local-ui-up
local-ui-up: ## Keycloak + PostgreSQL (demo data) + Redis in Docker; then run the API and portals (see README)
	$(PYTHON) scripts/local/generate.py
	docker compose -f scripts/local/docker-compose.yml up -d
	@echo "Next: make local-api   |   cd portals && pnpm dev:staff   |   cd portals && pnpm dev:applicant"
	@echo "Demo users and passwords: scripts/local/.generated/credentials.txt"

.PHONY: local-api
local-api: ## Run the Loan API against the local stack on :8000
	cd services/loan-api/src && set -a && . ../../../scripts/local/.generated/api.env && set +a && $(PYTHON) -m uvicorn entrypoints.api.main:app --port 8000 --reload

.PHONY: local-ui-down
local-ui-down: ## Stop the local stack and delete its data (demo data is re-seeded on the next up)
	docker compose -f scripts/local/docker-compose.yml down -v

.PHONY: pf-clickhouse
pf-clickhouse: ## Port-forward ClickHouse HTTP API to localhost:8123 (for local notebooks)
	@echo "ClickHouse available at localhost:8123"
	@echo "Python: clickhouse_connect.get_client(host='localhost', port=8123)"
	kubectl port-forward -n data-services svc/clickhouse-server 8123:8123

.PHONY: pf-mlflow
pf-mlflow: ## Port-forward MLflow UI to localhost:5000
	@echo "MLflow UI available at http://localhost:5000"
	kubectl port-forward -n model-registry svc/mlflow 5000:80

.PHONY: pf-minio-training
pf-minio-training: ## Port-forward training MinIO API (9000) and console (9090) to localhost
	@echo "MinIO API: localhost:9000  |  Console: http://localhost:9090"
	@echo "Credentials: use MINIO_ACCESS_KEY / MINIO_SECRET_KEY from your local .env"
	kubectl port-forward -n training-data svc/training-minio 9000:9000 &
	kubectl port-forward -n training-data svc/training-minio-console 9090:9090

.PHONY: pf-kafka-ui
pf-kafka-ui: ## Port-forward Kafka UI to localhost:8080
	@echo "Kafka UI available at http://localhost:8080"
	kubectl port-forward -n data-services svc/kafka-ui 8080:8080

.PHONY: pf-postgres
pf-postgres: ## Port-forward PgBouncer to localhost:6432 (connection-pooled access to ops-postgres)
	@echo "PostgreSQL available at localhost:6432 (via PgBouncer)"
	@echo "psql: PGPASSWORD=$$OPS_DB_PASSWORD psql -h localhost -p 6432 -U ops_admin -d operations"
	kubectl port-forward -n data-services svc/ops-pgbouncer 6432:6432

.PHONY: pf-kafka
pf-kafka: ## Port-forward Kafka broker to localhost:9092 (for load tests / local consumers)
	@echo "Kafka broker available at localhost:9092"
	kubectl port-forward -n data-services svc/kafka-broker 9092:9092

.PHONY: k8s-restart
k8s-restart: ## Resume the platform after `minikube stop` (resubmits Flink jobs, re-registers Debezium; idempotent)
	./scripts/restart-platform.sh

.PHONY: cleanup-load-test
cleanup-load-test: ## Reset platform state after an E2E load test (hard mode)
	./scripts/cleanup_load_test.sh --mode hard

.PHONY: cleanup-load-test-soft
cleanup-load-test-soft: ## Reset offsets after a load test, preserving CDC slot/topic state
	@test -n "$(TEST_START_TS)" || (echo "TEST_START_TS is required, e.g. make cleanup-load-test-soft TEST_START_TS=2026-04-27T12:00:00Z" && exit 2)
	./scripts/cleanup_load_test.sh --mode soft --test-start-ts "$(TEST_START_TS)"

.PHONY: k8s-up
k8s-up: ## Start the Minikube profile exactly as the lab runs it (GPUs, Calico, network mlops; empty MINIKUBE_GPUS= for no GPU)
	@echo "WARNING: changing MINIKUBE_K8S_VERSION on an existing profile resets the cluster; see docs/03-handoff/test-env-runbook.md"
	minikube start -p $(MINIKUBE_PROFILE) --kubernetes-version=$(MINIKUBE_K8S_VERSION) --driver=$(MINIKUBE_DRIVER) --container-runtime=docker --cpus=$(MINIKUBE_CPUS) --memory=$(MINIKUBE_MEMORY) --disk-size=$(MINIKUBE_DISK) $(if $(MINIKUBE_GPUS),--gpus=$(MINIKUBE_GPUS)) --cni=$(MINIKUBE_CNI) --network=$(MINIKUBE_NETWORK)
	minikube -p $(MINIKUBE_PROFILE) addons enable ingress
	minikube -p $(MINIKUBE_PROFILE) addons enable metrics-server
	minikube -p $(MINIKUBE_PROFILE) addons enable storage-provisioner
	minikube -p $(MINIKUBE_PROFILE) addons enable default-storageclass
	$(if $(MINIKUBE_GPUS),minikube -p $(MINIKUBE_PROFILE) addons enable nvidia-device-plugin)
	kubectl apply -k platform/foundation/ingress-nginx

.PHONY: build-api
build-api: ## Build the API Docker image for K8s (loads into Minikube if driver=docker)
	@echo "Building API image for System..."
	@eval $$(minikube -p $(MINIKUBE_PROFILE) docker-env) && \
	docker build -t ngnquanq/credit-risk-api:$(IMAGE_TAG) -f services/loan-api/Dockerfile .
	@echo "API image built and loaded into Minikube"

.PHONY: build-consumers
build-consumers: ## Build Consumer Services image for K8s
	@echo "Building Consumers image for System..."
	@eval $$(minikube -p $(MINIKUBE_PROFILE) docker-env) && \
	docker build -t ngnquanq/credit-risk-consumers:$(IMAGE_TAG) -f services/loan-api/src/entrypoints/Dockerfile .
	@echo "Consumers image built and loaded into Minikube"

.PHONY: build-feast-repo
build-feast-repo: ## Build and push Feast repo image to DockerHub (required before k8s-feature-registry)
	@echo "Building and pushing Feast repo image..."
	docker build -t ngnquanq/feast-repo:v19 ./services/feature-store/feast_repo/
	docker push ngnquanq/feast-repo:v19
	@echo "Feast repo image pushed to DockerHub"

.PHONY: k8s-shared-config
k8s-shared-config: ## Create the shared-endpoints ConfigMap in every namespace that reads it (public addresses only)
	for ns in data-services api-gateway feature-registry model-registry model-serving kserve portals identity; do kubectl create ns $$ns --dry-run=client -o yaml | kubectl apply -f -; done
	kubectl apply -k platform/config/namespaces

.PHONY: k8s-preflight
k8s-preflight: ## Check the tools and the interpreter the deploy targets call before starting
	@missing=""; for t in kubectl minikube docker; do command -v $$t >/dev/null 2>&1 || missing="$$missing $$t"; done; \
	test -n "$(PYTHON)" || missing="$$missing python"; \
	if [ -n "$$missing" ]; then echo "Missing required tools:$$missing" >&2; exit 2; fi

.PHONY: k8s-core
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
	kubectl apply --server-side \
		-f platform/foundation/observability/monitoring/kube-prometheus-stack/crds/crd-servicemonitors.yaml \
		-f platform/foundation/observability/monitoring/kube-prometheus-stack/crds/crd-podmonitors.yaml
	kubectl wait --for=condition=Established --timeout=120s \
		crd/servicemonitors.monitoring.coreos.com crd/podmonitors.monitoring.coreos.com
	@echo "Deploying API Gateway (Namespace: api-gateway)..."
	kubectl apply -k services/loan-api/deploy/api/
	kubectl apply -k services/loan-api/deploy/decision-recorder/
	@echo "Core Platform deployed."

.PHONY: k8s-knative-serving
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

.PHONY: k8s-knative-eventing
k8s-knative-eventing: ## Install Knative Eventing v1.13.7 (from vendored manifests)
	@echo "Installing Knative Eventing v1.13.7..."
	kubectl apply -f platform/ml/knative/vendor/eventing/v1.13.7-eventing-crds.yaml
	kubectl wait --for=condition=Established --all --timeout=300s crd
	kubectl apply -f platform/ml/knative/vendor/eventing/v1.13.7-eventing-core.yaml
	kubectl wait --for=condition=available --timeout=300s deployment/eventing-controller -n knative-eventing
	@echo "Knative Eventing installed"

.PHONY: k8s-knative-kafka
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

.PHONY: k8s-knative-stack
k8s-knative-stack: k8s-knative-serving k8s-knative-eventing k8s-knative-kafka ## Install complete Knative stack
	@echo "Applying Knative configuration..."
	sed 's#<set-via-KAFKA_BOOTSTRAP_SERVERS>#$(KAFKA_BOOTSTRAP_SERVERS)#' platform/ml/knative/serving-config.yaml | kubectl apply -f -
	@echo "Knative stack installed (Serving + Eventing + Kafka)"

.PHONY: k8s-scoring-pipeline
k8s-scoring-pipeline: ## Deploy scoring event pipeline (Sequence + KafkaSource + KafkaSinks)
	@echo "Deploying scoring pipeline..."
	kubectl apply -k services/scoring/deploy/
	@echo "Scoring pipeline deployed (KafkaSource to Sequence to InferenceService to KafkaSink)"

.PHONY: k8s-knative-complete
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

.PHONY: k8s-kserve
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

.PHONY: k8s-model-serving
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

.PHONY: build-triton
build-triton: ## Check the FIL-only Triton image exists in the Minikube daemon (compose it from the r26.10 server repo if not)
	@eval $$(minikube -p $(MINIKUBE_PROFILE) docker-env) && \
	if docker image inspect $(TRITON_IMAGE) >/dev/null 2>&1; then echo "$(TRITON_IMAGE) is present"; \
	else echo "$(TRITON_IMAGE) is missing. Compose it: git clone -b r26.10 https://github.com/triton-inference-server/server && cd server && python compose.py --backend fil --container-version 26.10 --output-name $(TRITON_IMAGE)" >&2; exit 2; fi

.PHONY: build-promoter
build-promoter: ## Build the promoter image into the Minikube daemon (tags: git short sha and IMAGE_TAG)
	@eval $$(minikube -p $(MINIKUBE_PROFILE) docker-env) && \
	docker build -f services/model-lifecycle/promoter/Dockerfile -t crs/promoter:$(GIT_SHA) -t crs/promoter:$(IMAGE_TAG) .
	@echo "crs/promoter:$(GIT_SHA) built"

.PHONY: check-production-policy
check-production-policy: ## Validate the checked-in production policy with scoring's startup gate
	PYTHONPATH=services:libs $(PYTHON) -m scoring.policy

.PHONY: build-scoring
build-scoring: $(if $(filter prod,$(ENV)),check-production-policy) ## Build the scoring service image into the Minikube daemon
	@eval $$(minikube -p $(MINIKUBE_PROFILE) docker-env) && \
	docker build -f services/scoring/Dockerfile -t dev.local/crs/scoring:$(GIT_SHA) -t dev.local/crs/scoring:$(IMAGE_TAG) .

.PHONY: k8s-model-buckets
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

.PHONY: k8s-triton
k8s-triton: ## Deploy Triton (TRITON_DEVICE=gpu|cpu)
	@test "$(TRITON_DEVICE)" = gpu -o "$(TRITON_DEVICE)" = cpu || (echo "TRITON_DEVICE must be gpu or cpu" >&2 && exit 2)
	@$(MAKE) k8s-shared-config
	kubectl apply -k platform/ml/triton$(if $(filter cpu,$(TRITON_DEVICE)),/cpu,)
	kubectl -n model-serving rollout status deploy/triton --timeout=600s

.PHONY: k8s-promoter
k8s-promoter: ## Deploy the promoter; it writes the scoring routing ConfigMap in kserve (TRITON_DEVICE=gpu|cpu, must match k8s-triton)
	@test "$(TRITON_DEVICE)" = gpu -o "$(TRITON_DEVICE)" = cpu || (echo "TRITON_DEVICE must be gpu or cpu" >&2 && exit 2)
	@$(MAKE) k8s-shared-config
	kubectl apply -k services/model-lifecycle/promoter/deploy/kserve-rbac/
	kubectl kustomize services/model-lifecycle/promoter/deploy/ | sed 's#<set-via-TRITON_DEVICE>#$(TRITON_DEVICE)#' | kubectl apply -f -
	kubectl -n model-serving rollout status deploy/promoter --timeout=300s

.PHONY: k8s-scoring
k8s-scoring: ## Deploy the scoring service (one Knative Service; the Sequence points at it)
	kubectl apply -k services/scoring/deploy/

.PHONY: k8s-feature-registry
k8s-feature-registry: build-feast-repo ## Deploy Feast feature registry + Redis online store (Redis has no volume: disposable lab data)
	@echo "Deploying Feast feature registry..."
	kubectl create ns feature-registry || true
	kubectl apply -k ./services/feature-store/deploy/
	@echo "Feast feature registry deployed (namespace: feature-registry)"
