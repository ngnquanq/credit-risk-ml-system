.DEFAULT_GOAL := help

# Load local deployment settings for command execution. Help only reads command descriptions.
ifneq ($(ENV),prod)
ifneq ($(filter-out help,$(or $(MAKECMDGOALS),help)),)
ifneq (,$(wildcard .env))
    include .env
    export
endif
endif
endif

MINIKUBE_PROFILE ?= mlops
MINIKUBE_DRIVER ?= docker
MINIKUBE_K8S_VERSION ?= v1.32.0
MINIKUBE_CPUS ?= 20
MINIKUBE_MEMORY ?= 24000
MINIKUBE_DISK ?= 80g
MINIKUBE_GPUS ?= all
MINIKUBE_CNI ?= calico
MINIKUBE_NETWORK ?= mlops
K8S_CONTEXT ?= $(MINIKUBE_PROFILE)

PYTHON ?= $(shell command -v python 2>/dev/null || command -v python3 2>/dev/null)
# Where services find each other: one definition (platform/config/endpoints)
# The tag of the images built locally; platform/config/images sets the same tag in manifests.
IMAGE_TAG ?= dev
GIT_SHA ?= $(shell git rev-parse --short HEAD 2>/dev/null || echo unknown)
TRITON_DEVICE ?= gpu
# Where `make k8s-export-training-snapshot` writes (ClickHouse s3() target). Target eks-oss sets it to the S3 endpoint and bucket.
TRAINING_EXPORT_URL ?= http://training-minio.training-data.svc.cluster.local:9000/training-data
TRAINING_EXPORT_ACCESS_KEY ?= $(MINIO_ACCESS_KEY)
TRAINING_EXPORT_SECRET_KEY ?= $(MINIO_SECRET_KEY)
TRITON_IMAGE ?= crs/tritonserver-fil:26.10
ROLLOUT_SLOW ?= 600s  # first deploy on a cold node pulls large images; used for Kafka and ClickHouse
endpoint = $(shell sed -n 's/^$(1)=//p' platform/config/endpoints/endpoints.env)
KAFKA_BOOTSTRAP_SERVERS = $(call endpoint,KAFKA_BOOTSTRAP_SERVERS)
OPS_DB_HOST_ENDPOINT = $(call endpoint,OPS_DB_HOST)

ENV ?= test
EMULATOR_PREPARE = $(EKS_OSS)/scripts/emulator-prepare.sh
validate_target_env = @case "$(ENV)" in test|prod) ;; *) echo "ENV must be test or prod" >&2; exit 2 ;; esac
recursive_make = $(MAKE)
run_target_k8s = @$(if $(filter test,$(ENV)),ENV=test MINIKUBE_PROFILE="$(MINIKUBE_PROFILE)" bash scripts/test-env/with-cluster.sh )$(recursive_make) $(1)
include scripts/test-env/lab-endpoint.env
EMULATOR_STATE_DIR ?= $(HOME)/crs-logs/p0/emulator-home/$(LAB_EMULATOR_PORT)

# Commands are defined by their owning area.
COMMAND_FILES := Makefile $(sort $(wildcard make/*.mk))
include $(filter-out Makefile,$(COMMAND_FILES))

.PHONY: help
help: ## List available commands
	@awk '/^[a-zA-Z0-9_-]+:.*## / { target = $$1; sub(/:$$/, "", target); sub(/^.*## /, ""); printf "  %-32s %s\n", target, $$0 }' $(COMMAND_FILES) | LC_ALL=C sort

.PHONY: contracts
contracts: ## Regenerate cross-language contracts (OpenAPI for the portals, reason map)
	$(PYTHON) scripts/export_openapi.py
	$(PYTHON) contracts/feature_catalog/export.py reason-map contracts/reason_map.json

.PHONY: check-portal-types
check-portal-types: ## Fail when portals/packages/api/src/schema.d.ts differs from the OpenAPI contract (needs npx and the npm registry; CI runs it too)
	@generated=$$(npx --yes openapi-typescript@7.4.3 contracts/openapi/loan-api.json 2>/dev/null) && printf '%s\n' "$$generated" | diff -u portals/packages/api/src/schema.d.ts -

.PHONY: check-release-digests
check-release-digests: ## Fail unless every UAT overlay image is pinned by a real sha256 digest (no placeholder, no mutable tag); run before applying it
	$(PYTHON) scripts/check-release-digests.py platform/environments/uat/kustomization.yaml

.PHONY: check
check: ## Local gate: lint, tests, and contracts unchanged
	ruff check --select F services/loan-api/src services tests scripts
	lint-imports
	OTEL_SDK_DISABLED=true $(PYTHON) -m pytest tests/unit tests/integration services/warehouse-orchestration/tests -q
	$(MAKE) contracts
	git diff --exit-code contracts/
	$(MAKE) check-shared-modules
