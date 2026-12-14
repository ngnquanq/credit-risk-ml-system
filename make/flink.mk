# Flink durable checkpoints on in-cluster MinIO (ADR-0007, docs/runbooks/flink-restore.md). Not part of k8s-streaming:
# the running lab jobs are not touched until the user resubmits them with these targets.

FLINK_COLD_START_MODE ?= earliest-offset
FLINK_CHECKPOINT_OVERLAY = $(if $(filter aws-managed,$(TARGET)),$(AWS_MANAGED)/flink/$(ENV),services/stream-features/overlays/checkpoints-minio)

.PHONY: k8s-flink-state-secret
k8s-flink-state-secret: ## Create Secret flink-state-credentials (random keys, never printed) unless it exists
	@kubectl -n data-services get secret flink-state-credentials >/dev/null 2>&1 \
	  && echo "flink-state-credentials exists; kept" \
	  || kubectl -n data-services create secret generic flink-state-credentials \
	       --from-literal=MINIO_ROOT_USER="flink$$(openssl rand -hex 4)" --from-literal=MINIO_ROOT_PASSWORD="$$(openssl rand -hex 24)" >/dev/null

.PHONY: k8s-flink-checkpoints
k8s-flink-checkpoints: k8s-flink-state-secret ## Apply Flink with checkpoints on MinIO and wait for both jobs (stop any running jobs before recovery)
	@echo "Flink cold-start mode: $(FLINK_COLD_START_MODE) (applies when no checkpoint exists; set FLINK_COLD_START_MODE=latest-offset to skip the Kafka history)"
	$(PYTHON) scripts/test-env/flink_recover.py "$(FLINK_CHECKPOINT_OVERLAY)" "$(FLINK_COLD_START_MODE)"
	$(MAKE) k8s-flink-wait

.PHONY: k8s-flink-wait
k8s-flink-wait:
	kubectl -n data-services wait --for=condition=complete job/flink-submit-pii job/flink-submit-bureau --timeout=420s
	$(PYTHON) scripts/test-env/flink_jobs.py --wait 180 $(if $(and $(filter test,$(ENV)),$(filter aws-managed,$(TARGET))),--target aws-managed)

.PHONY: k8s-kafka-ha
k8s-kafka-ha: ## Replace the single broker with three (RF 3, min ISR 2); topics are recreated
	kubectl delete statefulset kafka-broker -n data-services --ignore-not-found
	kubectl apply -f platform/foundation/integration/message-broker/ha/01-kafka-ha.yaml
	kubectl rollout status statefulset/kafka-broker -n data-services --timeout=600s

.PHONY: build-flink
build-flink: ## Build PyFlink image into Minikube (required before k8s-streaming)
	@echo "Building PyFlink image for System..."
	@eval $$(minikube -p $(MINIKUBE_PROFILE) docker-env) && \
	docker build -t flink-pyflink:$(IMAGE_TAG) -f services/stream-features/flink/Dockerfile services/stream-features/flink
	@echo "PyFlink image built and loaded into Minikube"

.PHONY: k8s-kafka-topics
k8s-kafka-topics: ## Ensure required Kafka topics are created
	@echo "Creating Kafka topics..."
	kubectl delete job kafka-create-topics -n data-services --ignore-not-found
	kubectl apply -f platform/foundation/integration/message-broker/04-kafka-init.yaml
	@echo "Waiting for topic creation job to complete..."
	kubectl wait --for=condition=complete job/kafka-create-topics -n data-services --timeout=300s
	@echo "Kafka topics verified."

.PHONY: k8s-streaming
k8s-streaming: build-flink k8s-kafka-topics ## Deploy Streaming Infrastructure (Flink + Query Services)
	@echo "Deploying Streaming Infrastructure..."
	kubectl apply -k services/stream-features/deploy/
	$(MAKE) k8s-flink-wait TARGET=eks-oss
	kubectl apply -k services/loan-api/deploy/consumers/
	@echo "Streaming Infrastructure deployed."
	@echo "  API: http://$$(minikube -p $(MINIKUBE_PROFILE) ip)/api/v1"
	@echo "  DB: ops-postgres.data-services.svc.cluster.local:5432"
