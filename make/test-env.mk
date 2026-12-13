# Test environment: Minikube (profile mlops) plus the AWS Emulator. One environment, also the one development runs on.
# Scripts: scripts/test-env/. Runbook: docs/03-handoff/test-env-runbook.md. ENV is always test here (prod is refused).

TEST_ENV_DIR := scripts/test-env
TARGET ?= eks-oss

.PHONY: check-shared-modules
check-shared-modules: ## Check that vendored Python modules match their sources
	$(PYTHON) scripts/sync_shared_modules.py --check

.PHONY: test-env-up
test-env-up: ## Test env up, idempotent, safe after a reboot (TARGET=eks-oss|aws-managed; aws-managed requires CONFIRM_KAFKA_SWITCH=1)
	@ENV=$(ENV) MINIKUBE_PROFILE="$(MINIKUBE_PROFILE)" TARGET=$(TARGET) PYTHON="$(PYTHON)" bash $(TEST_ENV_DIR)/up.sh

.PHONY: test-env-e2e
test-env-e2e: ## Test env end-to-end: api_flow plus one decision per application, readiness, DLQ, PII and Triton checks; JSON summary, non-zero on failure
	@ENV=$(ENV) MINIKUBE_PROFILE="$(MINIKUBE_PROFILE)" TARGET=$(TARGET) PYTHON="$(PYTHON)" bash $(TEST_ENV_DIR)/e2e.sh

.PHONY: test-env-status
test-env-status: ## Test env status table: Minikube, emulator, key deployments, Flink jobs, PII from an earlier emulator
	@ENV=$(ENV) MINIKUBE_PROFILE="$(MINIKUBE_PROFILE)" TARGET="$(TARGET)" PYTHON="$(PYTHON)" bash $(TEST_ENV_DIR)/status.sh

.PHONY: test-env-down
test-env-down: ## Stop the emulator (its resources vanish); Minikube stays unless STOP_MINIKUBE=1
	@ENV=$(ENV) MINIKUBE_PROFILE="$(MINIKUBE_PROFILE)" STOP_MINIKUBE=$(STOP_MINIKUBE) bash $(TEST_ENV_DIR)/down.sh

.PHONY: test-env-flink-recover
test-env-flink-recover: ## Recover the two test Flink jobs from the latest checkpoint on the selected Minikube profile
	@ENV="$(ENV)" MINIKUBE_PROFILE="$(MINIKUBE_PROFILE)" bash $(TEST_ENV_DIR)/with-cluster.sh $(recursive_make) k8s-flink-checkpoints
