# KEDA: scale the Kafka consumers on consumer-group lag (ADR-0029). Not part of k8s-streaming; run it when the node has the memory.

KEDA_CHART_VERSION ?= 2.16.1
KEDA_NAMESPACE ?= keda

.PHONY: k8s-keda
k8s-keda: ## Install the KEDA operator (pinned Helm chart $(KEDA_CHART_VERSION), values in platform/foundation/keda/values.yaml)
	helm repo add kedacore https://kedacore.github.io/charts --force-update >/dev/null
	helm upgrade --install keda kedacore/keda --version $(KEDA_CHART_VERSION) -n $(KEDA_NAMESPACE) --create-namespace -f platform/foundation/keda/values.yaml --wait --timeout 300s

.PHONY: k8s-keda-scaledobjects
k8s-keda-scaledobjects: ## ScaledObjects for bureau-consumer, feature-consumer, decision-recorder; deletes the two pinned consumer HPAs first
	kubectl -n data-services delete hpa bureau-consumer-hpa feature-consumer-hpa --ignore-not-found
	kubectl apply -k platform/foundation/keda/scaledobjects

.PHONY: k8s-keda-remove
k8s-keda-remove: ## Remove the ScaledObjects and restore the pinned HPAs of the consumers
	kubectl delete -k platform/foundation/keda/scaledobjects --ignore-not-found
	kubectl apply -f services/loan-api/deploy/consumers/02-bureau-hpa.yaml -f services/loan-api/deploy/consumers/03-feature-hpa.yaml
