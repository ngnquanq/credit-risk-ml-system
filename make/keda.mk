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

# Production KEDA and CloudNativePG are deliberate separate stages after k8s-target-<target> ENV=prod: each needs inputs that
# only exist once that target is applied. They are not part of the apply sequence so a missing prerequisite stops here, loudly.
.PHONY: k8s-keda-prod
k8s-keda-prod: ## Prod: ScaledObjects with broker authentication (TARGET=eks-oss|aws-managed, ENV=prod; needs k8s-keda and the target applied)
	@test "$(ENV)" = prod || (echo "k8s-keda-prod needs ENV=prod" >&2 && exit 2)
	@test "$(TARGET)" = eks-oss -o "$(TARGET)" = aws-managed || (echo "Set TARGET=eks-oss or TARGET=aws-managed" >&2 && exit 2)
	@kubectl -n $(KEDA_NAMESPACE) get deploy keda-operator >/dev/null || (echo "Install the operator first: make k8s-keda" >&2 && exit 2)
	@kubectl -n data-services get secret kafka-client-credentials >/dev/null || (echo "Secret kafka-client-credentials is missing in data-services: apply the target first" >&2 && exit 2)
	@kubectl -n api-gateway get secret kafka-client-credentials >/dev/null || (echo "Secret kafka-client-credentials is missing in api-gateway: apply the target first" >&2 && exit 2)
	kubectl -n data-services delete hpa bureau-consumer-hpa feature-consumer-hpa --ignore-not-found
	kubectl kustomize --load-restrictor LoadRestrictionsNone platform/targets/$(TARGET)/keda-prod | kubectl apply -f -
	kubectl get scaledobject -A
