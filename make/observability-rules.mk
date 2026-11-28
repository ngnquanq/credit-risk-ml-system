# Alert rules for the kube-prometheus-stack (needs `make k8s-monitoring` first: PrometheusRule and ServiceMonitor CRDs).
.PHONY: k8s-alert-rules k8s-kafka-exporter

k8s-alert-rules: ## Apply the PrometheusRule for dead-letter growth and readiness timeouts (needs the monitoring stack and the Kafka exporter)
	kubectl apply -k platform/foundation/observability/monitoring/rules/

k8s-kafka-exporter: ## Deploy the pinned Kafka exporter (topic end offsets) in data-services; not part of the default deploy
	kubectl apply -k platform/foundation/observability/monitoring/kafka-exporter/
