# Kubeflow Pipelines for the retraining drill on the one-node lab (platform/ml/kubeflow/lab) and the drill's alert routing.

.PHONY: k8s-kubeflow-lab
k8s-kubeflow-lab: ## Lab: standalone KFP with the 2.18.3 API server, PostgreSQL and internal MinIO
	kubectl apply -k platform/ml/kubeflow/manifests/kustomize/cluster-scoped-resources
	kubectl wait --for condition=established --timeout=60s crd/applications.app.k8s.io
	kubectl apply -k platform/ml/kubeflow/lab
	kubectl -n kubeflow rollout status deploy/ml-pipeline --timeout=600s

.PHONY: k8s-kubeflow-lab-delete
k8s-kubeflow-lab-delete: ## Lab: remove the lab KFP install (keeps CRDs); frees its memory after the drill
	kubectl delete -k platform/ml/kubeflow/lab --ignore-not-found

.PHONY: k8s-drift-routing
k8s-drift-routing: ## Drift alert routing: Alertmanager routes, inhibitions, and the in-cluster receiver that logs each routed alert (needs k8s-monitoring)
	kubectl apply -k platform/foundation/observability/monitoring/model-drift/
	kubectl apply -k platform/foundation/observability/monitoring/alert-routing/

.PHONY: k8s-snapshot-writer
k8s-snapshot-writer: ## Lab: MinIO user snapshot-writer (write only credit-risk-snapshots) and its Secret in training-data; idempotent, prints no secret
	@bash scripts/lab/snapshot_writer.sh

# Publish one controlled drill snapshot (CSV + manifest + published pointer) from a one-off Job with the snapshot-writer Secret.
# SNAPSHOT_ID=drill-... CSV=path/to/payload [DRILL_ID=drill-1 declares the rows as new labelled test data]
# Controlled monitoring reports: SCRIPT=publish_drill_reports.py REPORT_PREFIX=model-monitoring/reports/drill REPORT_MODEL_VERSION=1
.PHONY: k8s-publish-drill-snapshot
k8s-publish-drill-snapshot: ## Lab: publish a controlled drill snapshot from a one-off Job that mounts snapshot-writer-credentials
	@test -n "$(SNAPSHOT_ID)" -a -f "$(CSV)" || (echo "usage: make k8s-publish-drill-snapshot SNAPSHOT_ID=... CSV=... [DRILL_ID=...]" >&2 && exit 2)
	@name=$$(echo "$(SNAPSHOT_ID)" | tr 'A-Z_.' 'a-z--' | cut -c1-40); \
	kubectl -n training-data create configmap "drill-snapshot-$$name" --from-file=payload="$(CSV)" \
	  --from-file=publish_drill_snapshot.py=scripts/lab/publish_drill_snapshot.py --from-file=publish_drill_reports.py=scripts/lab/publish_drill_reports.py --dry-run=client -o yaml | kubectl apply -f - >/dev/null; \
	sed -e "s/@NAME@/$$name/g" -e "s/@SNAPSHOT_ID@/$(SNAPSHOT_ID)/" -e "s/@DRILL_ID@/$(DRILL_ID)/" -e "s/@SCRIPT@/$(or $(SCRIPT),publish_drill_snapshot.py)/" \
	  -e "s#@REPORT_PREFIX@#$(REPORT_PREFIX)#" -e "s/@REPORT_MODEL_VERSION@/$(REPORT_MODEL_VERSION)/" \
	  platform/ml/training-data-storage/snapshot-writer/publish-job.yaml | kubectl apply -f -; \
	kubectl -n training-data wait --for=condition=complete "job/publish-drill-snapshot-$$name" --timeout=180s && \
	kubectl -n training-data logs "job/publish-drill-snapshot-$$name"

.PHONY: k8s-airflow-monitoring-access
k8s-airflow-monitoring-access: ## Lab: the retraining DAG's MinIO identity may read monitoring reports and snapshots and write policy review packages (never snapshots)
	@bash scripts/lab/airflow_monitoring_access.sh

.PHONY: k8s-training-data-storage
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

.PHONY: k8s-export-training-snapshot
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

.PHONY: k8s-kubeflow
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

.PHONY: k8s-ray
k8s-ray: ## Deploy Ray cluster for distributed hyperparameter tuning
	@echo "Deploying Ray cluster (1 head + 2 workers)..."
	kubectl create ns ray || true
	helm upgrade --install kuberay-operator ./platform/ml/kuberay-operator \
		-n ray -f platform/ml/kuberay-operator/values.yaml
	kubectl apply -f platform/ml/kuberay-operator/raycluster.yaml
	@echo "Ray cluster deployed (namespace: ray)"
	@echo "Check status: kubectl get raycluster -n ray"

.PHONY: k8s-model-registry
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
