# Lab operations: memory slimming, the lab Triton request, ingress options, emulator restore. Runbook: docs/03-handoff/test-env-runbook.md
.PHONY: lab-slim lab-full lab-status k8s-ingress-config k8s-triton-lab lab-emulator-restore

# Memory request of the lab Triton; platform/ml/triton/overlays/lab* carry the same value (a test checks they agree).
TRITON_LAB_MEMORY_REQUEST := 768Mi
TRITON_LAB_PATCH := [{"op":"replace","path":"/spec/template/spec/containers/0/resources/requests/memory","value":"$(TRITON_LAB_MEMORY_REQUEST)"}]

lab-slim: ## Lab: scale kafka-ui, MinIO consoles, Jaeger, Kibana to 0 (replicas recorded in kube-system/lab-slim-state; LAB_SLIM_KEEP="jaeger kibana" keeps some)
	@bash scripts/lab/slim.sh slim

lab-full: ## Lab: scale back what lab-slim stopped, to the recorded replicas
	@bash scripts/lab/slim.sh full

lab-status: ## Lab: candidates of lab-slim with current and recorded replicas
	@bash scripts/lab/slim.sh list

k8s-ingress-config: ## Lab: ingress-nginx answers 429 (not 503) when a rate limit trips (limit-req/limit-conn status code)
	kubectl apply -k platform/foundation/ingress-nginx

k8s-triton-lab: ## Lab: Triton with the 768Mi memory request (TRITON_DEVICE=gpu|cpu), from the lab overlays
	@test "$(TRITON_DEVICE)" = gpu -o "$(TRITON_DEVICE)" = cpu || (echo "TRITON_DEVICE must be gpu or cpu" >&2 && exit 2)
	kubectl apply -k platform/ml/triton/overlays/lab$(if $(filter cpu,$(TRITON_DEVICE)),-cpu,)
	kubectl -n model-serving rollout status deploy/triton --timeout=600s

lab-emulator-restore: ## Lab: after a reboot the AWS Emulator is empty with a new CA: KMS, secrets, CA ConfigMaps, ESO sync, pod restarts (DRY_RUN=1 lists the steps)
	@DRY_RUN=$(DRY_RUN) PYTHON="$(PYTHON)" bash scripts/lab/emulator_restore.sh
