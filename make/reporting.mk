# Reporting data for the BI dashboards: ClickHouse model_monitoring schema, its insert-only writer user, and the
# reporting-publish job (thresholds, model versions, sign-offs, score bin edges, development gains).
# Passwords are generated here, hashed (sha256) into ClickHouse config and stored in a Secret; they are never printed.

REPORTING_CH_NAMESPACE ?= data-services
REPORTING_CH_TARGET ?= sts/clickhouse-server
REPORTING_NAMESPACE ?= kserve
REPORTING_WRITER_SECRET ?= model-monitoring-writer
REPORTING_WRITER_XML := platform/analytics/data-warehouse/model-monitoring-writer.users.xml
REPORTING_DDL := ml_data_mart/ddl/model_monitoring.sql

.PHONY: reporting-schema
reporting-schema: ## Create the ClickHouse model_monitoring database and tables (idempotent)
	kubectl exec -i -n $(REPORTING_CH_NAMESPACE) $(REPORTING_CH_TARGET) -- clickhouse-client --multiquery < $(REPORTING_DDL)
	@echo "model_monitoring schema is in place"

.PHONY: reporting-writer-user
reporting-writer-user: ## Create ClickHouse user model_monitoring_writer (insert only on model_monitoring) and Secret model-monitoring-writer; reuses an existing Secret
	@kubectl create ns $(REPORTING_NAMESPACE) --dry-run=client -o yaml | kubectl apply -f - >/dev/null
	@kubectl get cm clickhouse-extra-users -n $(REPORTING_CH_NAMESPACE) >/dev/null 2>&1 || kubectl create cm clickhouse-extra-users -n $(REPORTING_CH_NAMESPACE) >/dev/null
	@set -e; \
	if kubectl get secret $(REPORTING_WRITER_SECRET) -n $(REPORTING_NAMESPACE) >/dev/null 2>&1; then \
	  pw=$$(kubectl get secret $(REPORTING_WRITER_SECRET) -n $(REPORTING_NAMESPACE) -o jsonpath='{.data.CLICKHOUSE_WRITER_PASSWORD}' | base64 -d); \
	else \
	  pw=$$(head -c 24 /dev/urandom | base64 | tr -d '/+=' | head -c 32); \
	  kubectl create secret generic $(REPORTING_WRITER_SECRET) -n $(REPORTING_NAMESPACE) --from-literal=CLICKHOUSE_WRITER_USER=model_monitoring_writer --from-literal=CLICKHOUSE_WRITER_PASSWORD="$$pw" >/dev/null; \
	fi; \
	hash=$$(printf '%s' "$$pw" | $(PYTHON) -c 'import hashlib,sys; print(hashlib.sha256(sys.stdin.read().encode()).hexdigest())'); \
	sed "s/@PASSWORD_SHA256@/$$hash/" $(REPORTING_WRITER_XML) | $(PYTHON) -c 'import json,sys; print(json.dumps({"data": {"model-monitoring-writer.xml": sys.stdin.read()}}))' | \
	  kubectl patch cm clickhouse-extra-users -n $(REPORTING_CH_NAMESPACE) --type=merge --patch-file=/dev/stdin >/dev/null
	@echo "ClickHouse user model_monitoring_writer and Secret $(REPORTING_WRITER_SECRET) are in place"

.PHONY: build-reporting-publish
build-reporting-publish: ## Build the reporting-publish image into the Minikube daemon
	@eval $$(minikube -p $(MINIKUBE_PROFILE) docker-env) && \
	docker build -f services/model-lifecycle/reporting-publish/Dockerfile -t crs/reporting-publish:$(GIT_SHA) -t crs/reporting-publish:$(IMAGE_TAG) .

.PHONY: reporting-publish-deploy
reporting-publish-deploy: reporting-schema reporting-writer-user ## Apply the schema, the writer user and the reporting-publish CronJob
	kubectl apply -k services/model-lifecycle/reporting-publish

.PHONY: reporting-publish-run
reporting-publish-run: ## Run reporting-publish once now (a Job from the CronJob, named by timestamp) and show its log
	@job=reporting-publish-manual-$$(date +%s); \
	kubectl create job $$job --from=cronjob/reporting-publish -n $(REPORTING_NAMESPACE) && \
	kubectl wait --for=condition=complete job/$$job -n $(REPORTING_NAMESPACE) --timeout=600s; \
	kubectl logs job/$$job -n $(REPORTING_NAMESPACE) --tail=50

.PHONY: reporting-test
reporting-test: ## Unit tests of the reporting data path (publish, thresholds, marts, sync)
	OTEL_SDK_DISABLED=true $(PYTHON) -m pytest tests/unit/bi tests/unit/model_lifecycle/monitoring tests/unit/model_lifecycle/reporting_publish -q -p no:warnings -o addopts=""

.PHONY: build-dbt
build-dbt: ## Build dbt-clickhouse image into Minikube (required before k8s-core deploys the dbt Job)
	@echo "Building dbt-clickhouse image for System..."
	@eval $$(minikube -p $(MINIKUBE_PROFILE) docker-env) && \
	docker build -t dbt-clickhouse:$(IMAGE_TAG) ./ml_data_mart
	@echo "dbt-clickhouse image built and loaded into Minikube"

.PHONY: k8s-load-dwh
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

.PHONY: k8s-dbt
k8s-dbt: ## Run dbt gold transformation (run after k8s-load-dwh completes)
	@echo "Deleting any previous dbt job..."
	kubectl delete job dbt-transform-gold -n data-services 2>/dev/null || true
	@echo "Applying dbt transformation job..."
	kubectl apply -k platform/analytics/data-warehouse/dbt/
	@echo "Waiting for dbt to complete (this may take a few minutes)..."
	kubectl wait --for=condition=complete job/dbt-transform-gold -n data-services --timeout=600s
	@echo "dbt gold transformation complete!"

.PHONY: k8s-parity-bureau
k8s-parity-bureau: ## Compare the dbt bureau features with the Flink UDF on a sample of customers (fails on any difference)
	./scripts/parity/bureau_parity.sh
