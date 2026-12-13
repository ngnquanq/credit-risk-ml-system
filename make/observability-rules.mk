# Alert rules for the kube-prometheus-stack (needs `make k8s-monitoring` first: PrometheusRule and ServiceMonitor CRDs).

.PHONY: k8s-alert-rules
k8s-alert-rules: ## Apply the PrometheusRule for dead-letter growth and readiness timeouts (needs the monitoring stack and the Kafka exporter)
	kubectl apply -k platform/foundation/observability/monitoring/rules/

.PHONY: k8s-kafka-exporter
k8s-kafka-exporter: ## Deploy the pinned Kafka exporter (topic end offsets) in data-services; not part of the default deploy
	kubectl apply -k platform/foundation/observability/monitoring/kafka-exporter/

GRAFANA_ENV_FILE ?= $(HOME)/crs-lab-grafana.env

.PHONY: build-model-monitoring
build-model-monitoring: ## Build the model monitoring job image into the Minikube daemon
	@eval $$(minikube -p $(MINIKUBE_PROFILE) docker-env) && \
	docker build -f services/model-lifecycle/monitoring/Dockerfile -t crs/model-monitoring:$(GIT_SHA) -t crs/model-monitoring:$(IMAGE_TAG) .

.PHONY: k8s-monitoring-clickhouse-user
k8s-monitoring-clickhouse-user: ## Create the read-only ClickHouse user for the monitoring job (password from MONITORING_CH_PASSWORD; only its sha256 reaches ClickHouse)
	@test -n "$$MONITORING_CH_PASSWORD" || (echo "MONITORING_CH_PASSWORD is required" >&2 && exit 2)
	@hash=$$(printf '%s' "$$MONITORING_CH_PASSWORD" | $(PYTHON) -c 'import hashlib,sys; print(hashlib.sha256(sys.stdin.read().encode()).hexdigest())') && \
	(kubectl get cm clickhouse-extra-users -n data-services >/dev/null 2>&1 || kubectl create cm clickhouse-extra-users -n data-services >/dev/null) && \
	HASH="$$hash" $(PYTHON) -c 'import json,os; x="<clickhouse><profiles><monitoring_readonly><readonly>1</readonly></monitoring_readonly></profiles><users><monitoring_reader><password_sha256_hex>"+os.environ["HASH"]+"</password_sha256_hex><networks><ip>10.0.0.0/8</ip></networks><profile>monitoring_readonly</profile><quota>default</quota><grants><query>GRANT SELECT ON application_mart.*</query></grants></monitoring_reader></users></clickhouse>"; print(json.dumps({"data": {"monitoring.xml": x}}))' | \
	  kubectl patch cm clickhouse-extra-users -n data-services --type=merge --patch-file=/dev/stdin >/dev/null  # merges its key: other users (superset_bi, model_monitoring_writer) stay
	@kubectl create ns kserve --dry-run=client -o yaml | kubectl apply -f - >/dev/null
	@kubectl create secret generic monitoring-clickhouse-reader -n kserve --from-literal=CLICKHOUSE_USER=monitoring_reader --from-literal=CLICKHOUSE_PASSWORD="$$MONITORING_CH_PASSWORD" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
	@echo "ClickHouse user monitoring_reader (read-only on application_mart) and Secret monitoring-clickhouse-reader are in place"

.PHONY: k8s-model-monitoring
k8s-model-monitoring: ## Deploy the daily model monitoring CronJob (PSI, CSI, shadow comparison, decision mix)
	kubectl apply -k platform/foundation/observability/monitoring/model-drift/
	kubectl apply -k services/model-lifecycle/monitoring/deploy-lab/

.PHONY: k8s-monitoring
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

.PHONY: k8s-tracing
k8s-tracing: ## Deploy Jaeger all-in-one and expose OTLP gRPC/HTTP plus the trace UI
	kubectl create namespace observability --dry-run=client -o yaml | kubectl apply -f -
	cd platform/foundation/observability/tracing/jaeger && \
		helm upgrade --install jaeger . -n observability -f values.custom.yaml
	kubectl apply -f platform/foundation/observability/tracing/jaeger-nodeport-services.yaml
	@echo "Jaeger deployed (namespace: observability)"
	@echo "Trace UI: http://localhost:30686 (via Minikube NodePort)"

.PHONY: k8s-alerting
k8s-alerting: ## Deploy the alert rules, their routing and kafka-exporter (needs k8s-monitoring and Kafka)
	kubectl apply -k platform/foundation/observability/monitoring/rules/
	kubectl apply -k platform/foundation/observability/monitoring/kafka-exporter/
	kubectl apply -k platform/foundation/observability/monitoring/alert-routing/

.PHONY: k8s-discord-webhook
k8s-discord-webhook: ## Store the Discord alert webhook (export DISCORD_WEBHOOK_URL, optional DISCORD_MENTION="<@&role-id>") and restart the receiver
	@test -n "$$DISCORD_WEBHOOK_URL" || (echo "DISCORD_WEBHOOK_URL is required (a Discord channel webhook URL)." && exit 2)
	@printf '%s' "$$DISCORD_WEBHOOK_URL" > $${TMPDIR:-/tmp}/.crs-discord-url && \
	 printf '%s' "$$DISCORD_MENTION" > $${TMPDIR:-/tmp}/.crs-discord-mention && \
	 kubectl -n monitoring create secret generic drift-discord --from-file=url=$${TMPDIR:-/tmp}/.crs-discord-url --from-file=mention=$${TMPDIR:-/tmp}/.crs-discord-mention --dry-run=client -o yaml | kubectl apply -f - ; \
	 rc=$$?; rm -f $${TMPDIR:-/tmp}/.crs-discord-url $${TMPDIR:-/tmp}/.crs-discord-mention; test $$rc -eq 0
	kubectl -n monitoring rollout restart deployment/drift-receiver
	kubectl -n monitoring rollout status deployment/drift-receiver --timeout=60s

.PHONY: k8s-observability
k8s-observability: k8s-monitoring k8s-tracing k8s-logging k8s-alerting ## Deploy the lab logging, metrics and trace backends and alerting
	@echo "Observability backends deployed. Application services export OTLP traces to Jaeger."

.PHONY: k8s-logging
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
