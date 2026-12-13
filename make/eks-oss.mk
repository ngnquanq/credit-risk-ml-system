# EKS OSS target rendering, secrets and overlay application.
EKS_OSS := platform/targets/eks-oss
EKS_OSS_TF := infra/terraform/targets/eks-oss
# The CPU variant of Triton: the same patch as platform/ml/triton/cpu (no GPU limit), as a variable because of its commas.
TRITON_CPU_PATCH := [{"op":"remove","path":"/spec/template/spec/containers/0/resources/limits/nvidia.com~1gpu"},{"op":"add","path":"/spec/template/spec/initContainers/0/env/-","value":{"name":"TRITON_DEVICE","value":"cpu"}}]
# Deployment input paths. Production reads explicitly supplied environment variables or files.
EKS_OSS_ENV_FILES ?= $(wildcard $(HOME)/crs-lab.env $(HOME)/crs-serving.env)
PROD_ENV_FILES ?=
ifeq ($(APPLY),1)
SECRET_APPLY := --apply
endif
TEST_SECRET_ENV = AWS_ENDPOINT_URL="$${AWS_ENDPOINT_URL:-$${EMULATOR_URL:-https://$(LAB_EMULATOR_IP):$(LAB_EMULATOR_PORT)}}" \
	AWS_CA_BUNDLE="$${AWS_CA_BUNDLE:-$(EMULATOR_STATE_DIR)/ca.pem}" \
	AWS_SHARED_CREDENTIALS_FILE="$${AWS_SHARED_CREDENTIALS_FILE:-$(EMULATOR_STATE_DIR)/emulator_credentials}"
write_target_secrets = $(if $(filter test,$(ENV)),$(TEST_SECRET_ENV) )$(PYTHON) $(1)/put_secrets.py --env $(ENV) \
	$(foreach f,$(if $(filter test,$(ENV)),$(EKS_OSS_ENV_FILES),$(PROD_ENV_FILES)),--env-file "$(f)") \
	$(if $(filter test,$(ENV)),$(2)) $(SECRET_APPLY)
verify_prod_backend = $(if $(and $(filter prod,$(ENV)),$(SECRET_APPLY)),bash scripts/prod-terraform.sh $(1) verify-backend)

ESO_STORES = $(if $(filter prod,$(ENV)),$(EKS_OSS)/stores-prod,platform/foundation/external-secrets/stores)
ESO_MAPPINGS = $(if $(filter prod,$(ENV)),$(EKS_OSS)/secret-mappings-prod,platform/foundation/external-secrets/secret-mappings)
ESO_RENDER_TARGET ?= eks-oss
WAIT_EXTERNAL_SECRET = kubectl wait --for=condition=Ready --timeout=180s

.PHONY: target-eks-oss-render
target-eks-oss-render: ## Terraform outputs of target eks-oss -> kustomize inputs in platform/targets/eks-oss/rendered (ENV=test|prod)
	$(validate_target_env)
	bash -o pipefail -c '$(if $(filter prod,$(ENV)),bash scripts/prod-terraform.sh eks-oss output,terraform -chdir=$(EKS_OSS_TF) output -json) | "$(PYTHON)" $(EKS_OSS_TF)/render_outputs.py --env $(ENV) --out-dir "$(CURDIR)/$(EKS_OSS)/rendered"'

.PHONY: target-eks-oss-put-secrets
target-eks-oss-put-secrets: ## Write Secrets Manager values for target eks-oss (ENV=test|prod; dry run unless APPLY=1)
	$(validate_target_env)
	$(call verify_prod_backend,eks-oss)
	$(call write_target_secrets,$(EKS_OSS_TF))

.PHONY: k8s-target-eks-oss-eso
k8s-target-eks-oss-eso: ## External Secrets Operator, the store and the ExternalSecrets for target eks-oss (needs Kubernetes 1.30 or newer for the v2.15.0 CRDs)
	$(validate_target_env)
	$(call run_target_k8s,apply-target-eso)

.PHONY: apply-target-eso
apply-target-eso:
	$(if $(filter prod,$(ENV)),@$(PYTHON) scripts/check-render-provenance.py $(EKS_OSS)/rendered --target $(ESO_RENDER_TARGET) --env $(ENV) --object-store $(if $(filter aws-managed,$(ESO_RENDER_TARGET)),s3,minio))
	@echo "-- External Secrets Operator, stores, mappings"
	kubectl kustomize $(EKS_OSS)/external-secrets-$(ENV) | kubectl apply --server-side --force-conflicts -f -
	kubectl wait --for=condition=established --timeout=120s crd/clustersecretstores.external-secrets.io crd/externalsecrets.external-secrets.io
	kubectl rollout status deployment/external-secrets -n external-secrets --timeout=180s
	kubectl rollout status deployment/external-secrets-webhook -n external-secrets --timeout=180s
	for ns in data-services api-gateway feature-registry model-serving kserve portals identity; do kubectl create ns $$ns --dry-run=client -o yaml | kubectl apply -f - ; done
	kubectl apply -k $(ESO_STORES)
	$(WAIT_EXTERNAL_SECRET) -k $(ESO_STORES)
	kubectl apply -k $(ESO_MAPPINGS)
	$(WAIT_EXTERNAL_SECRET) -k $(ESO_MAPPINGS)

.PHONY: k8s-target-eks-oss
k8s-target-eks-oss: $(if $(filter prod,$(ENV)),check-production-policy) ## Apply target eks-oss on top of the running stack (ENV=test|prod; run target-eks-oss-render and put-secrets first; SKIP_ESO=1 skips the operator)
	$(validate_target_env)
	$(call run_target_k8s,apply-eks-oss-overlay)

.PHONY: apply-eks-oss-overlay
apply-eks-oss-overlay:
	@test -f $(EKS_OSS)/rendered/target-config.env || (echo "run: make target-eks-oss-render ENV=$(ENV)" >&2 && exit 2)
	@$(PYTHON) scripts/check-render-provenance.py $(EKS_OSS)/rendered --target eks-oss --env $(ENV) --object-store minio
	@test "$(TRITON_DEVICE)" = gpu -o "$(TRITON_DEVICE)" = cpu || (echo "TRITON_DEVICE must be gpu or cpu" >&2 && exit 2)
	$(if $(filter test,$(ENV)),EMULATOR_URL="$${EMULATOR_URL:-https://$(LAB_EMULATOR_IP):$(LAB_EMULATOR_PORT)}" EMULATOR_STATE_DIR="$(EMULATOR_STATE_DIR)" bash "$(EMULATOR_PREPARE)")
	$(if $(filter 1,$(SKIP_ESO)),@echo "-- External Secrets Operator skipped (SKIP_ESO=1)",$(MAKE) apply-target-eso ENV=$(ENV))
	@echo "-- S3 endpoints and egress"
	kubectl kustomize $(EKS_OSS)/shared-config | kubectl apply -f -
	kubectl apply -k $(EKS_OSS)/egress-$(ENV)
	@echo "-- services"
	kubectl kustomize $(EKS_OSS)/triton/$(ENV) | kubectl apply -f -
	$(if $(filter cpu,$(TRITON_DEVICE)),kubectl -n model-serving patch deploy triton --type=json -p '$(TRITON_CPU_PATCH)')
	$(if $(filter test,$(ENV)),kubectl -n model-serving patch deploy triton --type=json -p '$(TRITON_LAB_PATCH)')
	kubectl kustomize $(EKS_OSS)/promoter/$(ENV) | sed 's#<set-via-TRITON_DEVICE>#$(TRITON_DEVICE)#' | kubectl apply -f -
	kubectl kustomize $(EKS_OSS)/scoring/$(ENV) | kubectl apply -f -
	kubectl create ns monitoring --dry-run=client -o yaml | kubectl apply -f -
	kubectl kustomize $(EKS_OSS)/monitoring/$(ENV) | kubectl apply -f -
	kubectl kustomize $(EKS_OSS)/feast/$(ENV) | kubectl apply -f -
	kubectl kustomize $(EKS_OSS)/api/$(ENV) | kubectl apply -f -
	$(if $(filter prod,$(ENV)),kubectl apply -k $(EKS_OSS)/gp3-default && kubectl apply -k $(EKS_OSS)/ingress-nlb && kubectl kustomize $(EKS_OSS)/flink | kubectl apply -f - && kubectl kustomize $(EKS_OSS)/consumers/prod | kubectl apply -f - && kubectl kustomize $(EKS_OSS)/decision-recorder/prod | kubectl apply -f -)
	# prod: the Knative KafkaChannel talks to the TLS + SCRAM broker (messaging/prod is applied with the broker, before this); the monitoring job's CA is the Secret kafka-ca-bundle (ExternalSecret), so k8s-transport-ca needs no kserve entry
	$(if $(filter prod,$(ENV)),kubectl apply -k $(EKS_OSS)/knative-channel-prod)
	$(if $(filter prod,$(ENV)),$(WAIT_EXTERNAL_SECRET) -n api-gateway externalsecret/kafka-client-credentials)
	$(if $(filter prod,$(ENV)),$(WAIT_EXTERNAL_SECRET) -n feature-registry externalsecret/kafka-client-credentials)
	$(if $(filter prod,$(ENV)),$(WAIT_EXTERNAL_SECRET) -n kserve externalsecret/kafka-client-credentials externalsecret/kafka-ca-bundle externalsecret/knative-kafka-auth)
	$(if $(filter prod,$(ENV)),$(WAIT_EXTERNAL_SECRET) -n knative-eventing externalsecret/knative-kafka-auth)
	@echo "-- restart the pods that read the endpoints at start"
	kubectl -n model-serving rollout restart deploy/triton deploy/promoter
	kubectl -n feature-registry rollout restart deploy/feast-stream
	kubectl -n api-gateway rollout restart deploy/api-service
	kubectl -n model-serving rollout status deploy/triton --timeout=600s
	kubectl -n model-serving rollout status deploy/promoter --timeout=300s
	kubectl -n api-gateway rollout status deploy/api-service --timeout=300s
