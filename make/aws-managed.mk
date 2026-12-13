# Target aws-managed (platform/targets/aws-managed, infra/terraform/targets/aws-managed): RDS, MSK and ElastiCache on EKS.
# Picked up by the Makefile through -include make/*.mk. ENV=test: Minikube plus the AWS Emulator (RDS and ElastiCache are
# Terraform-only there, Kafka runs on the emulator MSK with one broker). ENV=prod: real AWS (not run from here yet).
.PHONY: target-aws-managed-plan target-aws-managed-apply target-aws-managed-render target-aws-managed-put-secrets k8s-target-aws-managed

AWS_MANAGED := platform/targets/aws-managed
AWS_MANAGED_TF := infra/terraform/targets/aws-managed
AWS_MANAGED_KUSTOMIZE := kubectl kustomize --load-restrictor LoadRestrictionsNone
# Extra terraform arguments, for example AWS_MANAGED_TF_ARGS="-var name=crsb-managed -var name_prefix=crsb".
AWS_MANAGED_TF_ARGS ?=
AWS_MANAGED_TF_ENV = $(if $(filter test,$(ENV)),AWS_SHARED_CREDENTIALS_FILE="$${AWS_SHARED_CREDENTIALS_FILE:-$(EMULATOR_STATE_DIR)/emulator_credentials}" AWS_CA_BUNDLE="$${AWS_CA_BUNDLE:-$(EMULATOR_STATE_DIR)/ca.pem}")
AWS_MANAGED_TF_VARS = -var-file=$(if $(filter test,$(ENV)),test.tfvars -var ca_bundle="$${AWS_CA_BUNDLE:-$(EMULATOR_STATE_DIR)/ca.pem}" -var msk_ca_certificate_file="$${AWS_CA_BUNDLE:-$(EMULATOR_STATE_DIR)/ca.pem}",prod.tfvars) $(AWS_MANAGED_TF_ARGS)

target-aws-managed-plan: ## terraform plan of target aws-managed (ENV=test|prod; export TF_VAR_rds_master_password first; prod needs prod.tfvars)
	cd $(AWS_MANAGED_TF) && $(AWS_MANAGED_TF_ENV) terraform plan -input=false $(AWS_MANAGED_TF_VARS)

target-aws-managed-apply: ## terraform apply of target aws-managed (ENV=test only; prod is applied by the release checklist)
	@test "$(ENV)" = test || (echo "ENV=prod is applied by the release checklist, not from here" >&2 && exit 2)
	cd $(AWS_MANAGED_TF) && $(AWS_MANAGED_TF_ENV) terraform apply -input=false -auto-approve $(AWS_MANAGED_TF_VARS)

target-aws-managed-render: ## Terraform outputs of target aws-managed -> kustomize inputs in platform/targets/aws-managed/rendered, plus the S3/KMS/IRSA ones in platform/targets/eks-oss/rendered (ENV=test|prod)
	cd $(AWS_MANAGED_TF) && terraform output -json | $(PYTHON) render_outputs.py --env $(ENV) --out-dir $(CURDIR)/$(AWS_MANAGED)/rendered --eks-oss-out-dir $(CURDIR)/$(EKS_OSS)/rendered

target-aws-managed-put-secrets: ## Write the Secrets Manager values Terraform does not own (dry run unless APPLY=1; test uses the emulator key pair)
	AWS_ENDPOINT_URL="$${AWS_ENDPOINT_URL:-https://192.168.49.50:9297}" AWS_CA_BUNDLE="$${AWS_CA_BUNDLE:-$(EMULATOR_STATE_DIR)/ca.pem}" \
	AWS_SHARED_CREDENTIALS_FILE="$${AWS_SHARED_CREDENTIALS_FILE:-$(EMULATOR_STATE_DIR)/emulator_credentials}" \
	$(PYTHON) $(AWS_MANAGED_TF)/put_secrets.py $(foreach f,$(EKS_OSS_ENV_FILES),--env-file $(f)) \
	$(if $(filter test,$(ENV)),--emulator-credentials $(EMULATOR_STATE_DIR)/emulator_credentials) $(if $(APPLY),--apply)

k8s-target-aws-managed: $(if $(filter prod,$(ENV)),check-production-policy) ## Apply target aws-managed on top of the eks-oss S3/KMS pieces (ENV=test|prod; render and put-secrets first; test needs CONFIRM_KAFKA_SWITCH=1)
	@test -f $(AWS_MANAGED)/rendered/target-config.env || (echo "run: make target-aws-managed-render ENV=$(ENV)" >&2 && exit 2)
	@test "$(TRITON_DEVICE)" = gpu -o "$(TRITON_DEVICE)" = cpu || (echo "TRITON_DEVICE must be gpu or cpu" >&2 && exit 2)
	$(if $(filter test,$(ENV)),@test -n "$(CONFIRM_KAFKA_SWITCH)" || (echo "ENV=test repoints every Kafka client of the running stack to the emulator MSK and replaces the kafka-ca ConfigMaps; set CONFIRM_KAFKA_SWITCH=1 to do it" >&2 && exit 2))
	$(if $(filter test,$(ENV)),EMULATOR_STATE_DIR=$(EMULATOR_STATE_DIR) bash $(EKS_OSS)/scripts/emulator-prepare.sh)
	$(if $(filter test,$(ENV)),for ns in data-services api-gateway feature-registry kserve; do kubectl create ns $$ns --dry-run=client -o yaml | kubectl apply -f - ; kubectl create configmap kafka-ca -n $$ns --from-file=ca.crt=$(EMULATOR_STATE_DIR)/ca.pem --dry-run=client -o yaml | kubectl apply -f - ; done)
	$(if $(SKIP_ESO),@echo "-- External Secrets Operator skipped (SKIP_ESO set)",$(MAKE) k8s-target-eks-oss-eso ENV=$(ENV))
	@echo "-- endpoints and egress"
	$(AWS_MANAGED_KUSTOMIZE) $(AWS_MANAGED)/shared-config/$(ENV) | kubectl apply -f -
	kubectl apply -k $(EKS_OSS)/egress-$(ENV)
	@echo "-- topics (AdminClient; MSK has auto-creation off)"
	kubectl -n data-services delete job kafka-create-topics --ignore-not-found
	$(AWS_MANAGED_KUSTOMIZE) $(AWS_MANAGED)/messaging/$(ENV) | kubectl apply -f -
	kubectl -n data-services wait --for=condition=complete job/kafka-create-topics --timeout=300s
	@echo "-- services"
	kubectl kustomize $(EKS_OSS)/triton/$(ENV) | kubectl apply -f -
	$(if $(filter cpu,$(TRITON_DEVICE)),kubectl -n model-serving patch deploy triton --type=json -p '$(TRITON_CPU_PATCH)')
	kubectl kustomize $(EKS_OSS)/promoter/$(ENV) | sed 's#<set-via-TRITON_DEVICE>#$(TRITON_DEVICE)#' | kubectl apply -f -
	$(AWS_MANAGED_KUSTOMIZE) $(AWS_MANAGED)/scoring/$(ENV) | kubectl apply -f -
	$(AWS_MANAGED_KUSTOMIZE) $(AWS_MANAGED)/monitoring/$(ENV) | kubectl apply -f -
	$(AWS_MANAGED_KUSTOMIZE) $(AWS_MANAGED)/feast/$(ENV) | kubectl apply -f -
	$(AWS_MANAGED_KUSTOMIZE) $(AWS_MANAGED)/api/$(ENV) | kubectl apply -f -
	$(AWS_MANAGED_KUSTOMIZE) $(AWS_MANAGED)/consumers/$(ENV) | kubectl apply -f -
	$(AWS_MANAGED_KUSTOMIZE) $(AWS_MANAGED)/decision-recorder/$(ENV) | kubectl apply -f -
	$(AWS_MANAGED_KUSTOMIZE) $(AWS_MANAGED)/cdc/$(ENV) | kubectl apply -f -
	$(if $(filter prod,$(ENV)),kubectl apply -k $(EKS_OSS)/gp3-default && kubectl apply -k $(EKS_OSS)/ingress-nlb && $(AWS_MANAGED_KUSTOMIZE) $(AWS_MANAGED)/flink/prod | kubectl apply -f -)
	@echo "-- restart the pods that read the endpoints at start"
	kubectl -n model-serving rollout restart deploy/triton deploy/promoter
	kubectl -n feature-registry rollout restart deploy/feast-stream
	kubectl -n api-gateway rollout restart deploy/api-service deploy/decision-recorder
	kubectl -n data-services rollout restart deploy/debezium-connect
	kubectl -n model-serving rollout status deploy/triton --timeout=600s
	kubectl -n model-serving rollout status deploy/promoter --timeout=300s
	kubectl -n api-gateway rollout status deploy/api-service --timeout=300s
	@echo "-- CDC role (prod: GRANT rds_replication through CDC_REPLICATION_MODE=rds)"
	kubectl create -f platform/storage/operational-db/cdc-role-job.yaml
