# Flink durable checkpoints on in-cluster MinIO (ADR-0007, docs/runbooks/flink-restore.md). Not part of k8s-streaming:
# the running lab jobs are not touched until the user resubmits them with these targets.
.PHONY: k8s-flink-state-secret k8s-flink-checkpoints

FLINK_CHECKPOINT_OVERLAY := services/stream-features/overlays/checkpoints-minio

k8s-flink-state-secret: ## Create Secret flink-state-credentials (random keys, never printed) unless it exists
	@kubectl -n data-services get secret flink-state-credentials >/dev/null 2>&1 \
	  && echo "flink-state-credentials exists; kept" \
	  || kubectl -n data-services create secret generic flink-state-credentials \
	       --from-literal=MINIO_ROOT_USER="flink$$(openssl rand -hex 4)" --from-literal=MINIO_ROOT_PASSWORD="$$(openssl rand -hex 24)" >/dev/null

k8s-flink-checkpoints: ## Apply Flink with checkpoints on MinIO; the submit Jobs restore the newest checkpoint. Delete old submit Jobs first
	kubectl apply -k $(FLINK_CHECKPOINT_OVERLAY)
	kubectl -n data-services rollout status deploy/flink-state-minio --timeout=300s
