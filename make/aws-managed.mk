# Target aws-managed (platform/targets/aws-managed, infra/terraform/targets/aws-managed): RDS, MSK and ElastiCache on EKS.
# Picked up by the Makefile through the root command index. ENV=test: Minikube plus the AWS Emulator (RDS and ElastiCache are
# Terraform-only there, Kafka runs on the emulator MSK with one broker). ENV=prod: real AWS (not run from here yet).

AWS_MANAGED := platform/targets/aws-managed
AWS_MANAGED_TF := infra/terraform/targets/aws-managed
AWS_MANAGED_KUSTOMIZE := kubectl kustomize --load-restrictor LoadRestrictionsNone
# Extra terraform arguments, for example AWS_MANAGED_TF_ARGS="-var name=crsb-managed -var name_prefix=crsb".
AWS_MANAGED_TF_ARGS ?=
AWS_MANAGED_TF_ENV = $(if $(filter test,$(ENV)),AWS_SHARED_CREDENTIALS_FILE="$${AWS_SHARED_CREDENTIALS_FILE:-$(EMULATOR_STATE_DIR)/emulator_credentials}" AWS_CA_BUNDLE="$${AWS_CA_BUNDLE:-$(EMULATOR_STATE_DIR)/ca.pem}")
AWS_MANAGED_TF_VARS = -var-file=$(if $(filter test,$(ENV)),test.tfvars -var ca_bundle="$${AWS_CA_BUNDLE:-$(EMULATOR_STATE_DIR)/ca.pem}" -var msk_ca_certificate_file="$${AWS_CA_BUNDLE:-$(EMULATOR_STATE_DIR)/ca.pem}",prod.tfvars) $(AWS_MANAGED_TF_ARGS)

.PHONY: target-aws-managed-plan
target-aws-managed-plan: ## terraform plan of target aws-managed (ENV=test|prod; export TF_VAR_rds_master_password first; prod needs prod.tfvars)
	$(validate_target_env)
	$(if $(filter prod,$(ENV)),bash scripts/prod-terraform.sh aws-managed plan $(AWS_MANAGED_TF_ARGS),cd $(AWS_MANAGED_TF) && $(AWS_MANAGED_TF_ENV) terraform plan -input=false $(AWS_MANAGED_TF_VARS))

.PHONY: target-aws-managed-apply
target-aws-managed-apply: ## terraform apply of target aws-managed (ENV=test only; prod is applied by the release checklist)
	@test "$(ENV)" = test || (echo "ENV=prod is applied by the release checklist, not from here" >&2 && exit 2)
	@test -r "$(EMULATOR_PREPARE)" || (echo "Shared emulator preparation helper is missing" >&2 && exit 2)
	cd $(AWS_MANAGED_TF) && $(AWS_MANAGED_TF_ENV) terraform init -input=false
	cd $(AWS_MANAGED_TF) && $(AWS_MANAGED_TF_ENV) terraform apply -input=false -auto-approve $(AWS_MANAGED_TF_VARS)

.PHONY: target-aws-managed-render
target-aws-managed-render: ## Terraform outputs of target aws-managed -> kustomize inputs in platform/targets/aws-managed/rendered, plus the S3/KMS/IRSA ones in platform/targets/eks-oss/rendered (ENV=test|prod)
	$(validate_target_env)
	bash -o pipefail -c '$(if $(filter prod,$(ENV)),bash scripts/prod-terraform.sh aws-managed output,terraform -chdir=$(AWS_MANAGED_TF) output -json) | "$(PYTHON)" $(AWS_MANAGED_TF)/render_outputs.py --env $(ENV) --out-dir "$(CURDIR)/$(AWS_MANAGED)/rendered" --eks-oss-out-dir "$(CURDIR)/$(EKS_OSS)/rendered"'

.PHONY: target-aws-managed-put-secrets
target-aws-managed-put-secrets: ## Write Secrets Manager values Terraform does not own (ENV=test|prod; dry run unless APPLY=1)
	$(validate_target_env)
	$(call verify_prod_backend,aws-managed)
	$(call write_target_secrets,$(AWS_MANAGED_TF),--emulator-credentials "$(EMULATOR_STATE_DIR)/emulator_credentials")

.PHONY: k8s-target-aws-managed
k8s-target-aws-managed: $(if $(filter prod,$(ENV)),check-production-policy) ## Apply target aws-managed on top of the eks-oss S3/KMS pieces (ENV=test|prod; render and put-secrets first; test needs CONFIRM_KAFKA_SWITCH=1)
	$(validate_target_env)
	$(if $(filter test,$(ENV)),@test "$(CONFIRM_KAFKA_SWITCH)" = 1 || (echo "ENV=test switches Kafka clients to emulator MSK. Set CONFIRM_KAFKA_SWITCH=1." >&2 && exit 2))
	$(call run_target_k8s,apply-aws-managed-overlay)

.PHONY: apply-aws-managed-overlay
apply-aws-managed-overlay:
	@test -f $(AWS_MANAGED)/rendered/target-config.env || (echo "run: make target-aws-managed-render ENV=$(ENV)" >&2 && exit 2)
	@$(PYTHON) scripts/check-render-provenance.py $(AWS_MANAGED)/rendered --target aws-managed --env $(ENV) --object-store s3 --same-outputs-as $(EKS_OSS)/rendered
	@$(PYTHON) scripts/check-render-provenance.py $(EKS_OSS)/rendered --target aws-managed --env $(ENV) --object-store s3
	@test "$(TRITON_DEVICE)" = gpu -o "$(TRITON_DEVICE)" = cpu || (echo "TRITON_DEVICE must be gpu or cpu" >&2 && exit 2)
	$(if $(filter test,$(ENV)),EMULATOR_URL="$${EMULATOR_URL:-https://$(LAB_EMULATOR_IP):$(LAB_EMULATOR_PORT)}" EMULATOR_STATE_DIR="$(EMULATOR_STATE_DIR)" bash "$(EMULATOR_PREPARE)")
	$(if $(filter test,$(ENV)),for ns in data-services api-gateway feature-registry kserve; do kubectl create ns $$ns --dry-run=client -o yaml | kubectl apply -f - ; kubectl create configmap kafka-ca -n $$ns --from-file=ca.crt=$(EMULATOR_STATE_DIR)/ca.pem --dry-run=client -o yaml | kubectl apply -f - ; done)
	$(if $(filter 1,$(SKIP_ESO)),@echo "-- External Secrets Operator skipped (SKIP_ESO=1)",$(MAKE) apply-target-eso ENV=$(ENV) ESO_RENDER_TARGET=aws-managed)
	@echo "-- endpoints and egress"
	$(AWS_MANAGED_KUSTOMIZE) $(AWS_MANAGED)/shared-config/$(ENV) | kubectl apply -f -
	kubectl apply -k $(EKS_OSS)/egress-$(ENV)
	@echo "-- topics (AdminClient; MSK has auto-creation off)"
	kubectl apply -f platform/foundation/external-secrets/components/kafka-credentials-data-services/external-secret.yaml
	$(WAIT_EXTERNAL_SECRET) -n data-services externalsecret/kafka-client-credentials
	kubectl -n data-services delete job kafka-create-topics --ignore-not-found
	$(AWS_MANAGED_KUSTOMIZE) $(AWS_MANAGED)/messaging/$(ENV) | kubectl apply -f -
	kubectl -n data-services wait --for=condition=complete job/kafka-create-topics --timeout=300s
	@echo "-- services"
	kubectl kustomize $(EKS_OSS)/triton/$(ENV) | kubectl apply -f -
	$(if $(filter cpu,$(TRITON_DEVICE)),kubectl -n model-serving patch deploy triton --type=json -p '$(TRITON_CPU_PATCH)')
	$(if $(filter test,$(ENV)),kubectl -n model-serving patch deploy triton --type=json -p '$(TRITON_LAB_PATCH)')
	kubectl kustomize $(EKS_OSS)/promoter/$(ENV) | sed 's#<set-via-TRITON_DEVICE>#$(TRITON_DEVICE)#' | kubectl apply -f -
	$(AWS_MANAGED_KUSTOMIZE) $(AWS_MANAGED)/scoring/$(ENV) | kubectl apply -f -
	kubectl create ns monitoring --dry-run=client -o yaml | kubectl apply -f -
	$(AWS_MANAGED_KUSTOMIZE) $(AWS_MANAGED)/monitoring/$(ENV) | kubectl apply -f -
	$(AWS_MANAGED_KUSTOMIZE) $(AWS_MANAGED)/feast/$(ENV) | kubectl apply -f -
	$(AWS_MANAGED_KUSTOMIZE) $(AWS_MANAGED)/api/$(ENV) | kubectl apply -f -
	$(AWS_MANAGED_KUSTOMIZE) $(AWS_MANAGED)/consumers/$(ENV) | kubectl apply -f -
	$(AWS_MANAGED_KUSTOMIZE) $(AWS_MANAGED)/decision-recorder/$(ENV) | kubectl apply -f -
	$(AWS_MANAGED_KUSTOMIZE) $(AWS_MANAGED)/cdc/$(ENV) | kubectl apply -f -
	$(if $(filter prod,$(ENV)),kubectl apply -k $(EKS_OSS)/gp3-default && kubectl apply -k $(EKS_OSS)/ingress-nlb && $(AWS_MANAGED_KUSTOMIZE) $(AWS_MANAGED)/flink/prod | kubectl apply -f -)
	$(WAIT_EXTERNAL_SECRET) -n api-gateway externalsecret/kafka-client-credentials
	$(WAIT_EXTERNAL_SECRET) -n feature-registry externalsecret/kafka-client-credentials
	$(if $(filter prod,$(ENV)),$(WAIT_EXTERNAL_SECRET) -n feature-registry externalsecret/feast-redis-auth)
	$(WAIT_EXTERNAL_SECRET) -n kserve externalsecret/knative-kafka-auth
	$(if $(filter prod,$(ENV)),$(WAIT_EXTERNAL_SECRET) -n kserve externalsecret/kafka-client-credentials externalsecret/feast-redis-auth)
	@echo "-- restart the pods that read the endpoints at start"
	kubectl -n model-serving rollout restart deploy/triton deploy/promoter
	kubectl -n feature-registry rollout restart deploy/feast-stream
	kubectl -n api-gateway rollout restart deploy/api-service deploy/decision-recorder
	kubectl -n model-serving rollout status deploy/triton --timeout=600s
	kubectl -n model-serving rollout status deploy/promoter --timeout=300s
	kubectl -n api-gateway rollout status deploy/api-service --timeout=300s
	$(MAKE) k8s-cdc-register
