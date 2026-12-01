# Test environment: Minikube (profile mlops) plus the AWS Emulator. One environment, also the one development runs on.
# Scripts: scripts/test-env/. Runbook: docs/03-handoff/test-env-runbook.md. ENV is always test here (prod is refused).
.PHONY: test-env-up test-env-e2e test-env-status test-env-down

TEST_ENV_DIR := scripts/test-env
TARGET ?= eks-oss

test-env-up: ## Test env up, idempotent, safe after a reboot (TARGET=eks-oss|aws-managed; TEST_ENV_RESET_PII=1 deletes test applications with PII from an earlier emulator)
	@ENV=$(ENV) TARGET=$(TARGET) PYTHON="$(PYTHON)" bash $(TEST_ENV_DIR)/up.sh

test-env-e2e: ## Test env end-to-end: api_flow plus one decision per application, readiness, DLQ, PII and Triton checks; JSON summary, non-zero on failure
	@ENV=$(ENV) TARGET=$(TARGET) PYTHON="$(PYTHON)" bash $(TEST_ENV_DIR)/e2e.sh

test-env-status: ## Test env status table: Minikube, emulator, key deployments, Flink jobs, PII from an earlier emulator
	@bash $(TEST_ENV_DIR)/status.sh

test-env-down: ## Stop the emulator (its resources vanish); Minikube stays unless STOP_MINIKUBE=1
	@STOP_MINIKUBE=$(STOP_MINIKUBE) bash $(TEST_ENV_DIR)/down.sh
