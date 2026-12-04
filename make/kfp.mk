# Kubeflow Pipelines for the retraining drill on the one-node lab (platform/ml/kubeflow/lab) and the drill's alert routing.
.PHONY: k8s-kubeflow-lab k8s-kubeflow-lab-delete k8s-drift-routing

k8s-kubeflow-lab: ## Lab: standalone KFP with the 2.18.3 API server, PostgreSQL and internal MinIO
	kubectl apply -k platform/ml/kubeflow/manifests/kustomize/cluster-scoped-resources
	kubectl wait --for condition=established --timeout=60s crd/applications.app.k8s.io
	kubectl apply -k platform/ml/kubeflow/lab
	kubectl -n kubeflow rollout status deploy/ml-pipeline --timeout=600s

k8s-kubeflow-lab-delete: ## Lab: remove the lab KFP install (keeps CRDs); frees its memory after the drill
	kubectl delete -k platform/ml/kubeflow/lab --ignore-not-found

k8s-drift-routing: ## Drift alert routing: Alertmanager routes, inhibitions, and the in-cluster receiver that logs each routed alert (needs k8s-monitoring)
	kubectl apply -k platform/foundation/observability/monitoring/model-drift/
	kubectl apply -k platform/foundation/observability/monitoring/alert-routing/

.PHONY: k8s-snapshot-writer
k8s-snapshot-writer: ## Lab: MinIO user snapshot-writer (write only credit-risk-snapshots) and its Secret in training-data; idempotent, prints no secret
	@bash scripts/lab/snapshot_writer.sh

.PHONY: k8s-publish-drill-snapshot
# Publish one controlled drill snapshot (CSV + manifest + published pointer) from a one-off Job with the snapshot-writer Secret.
# SNAPSHOT_ID=drill-... CSV=path/to/payload [DRILL_ID=drill-1 declares the rows as new labelled test data]
# Controlled monitoring reports: SCRIPT=publish_drill_reports.py REPORT_PREFIX=model-monitoring/reports/drill REPORT_MODEL_VERSION=1
k8s-publish-drill-snapshot: ## Lab: publish a controlled drill snapshot from a one-off Job that mounts snapshot-writer-credentials
	@test -n "$(SNAPSHOT_ID)" -a -f "$(CSV)" || (echo "usage: make k8s-publish-drill-snapshot SNAPSHOT_ID=... CSV=... [DRILL_ID=...]" >&2 && exit 2)
	@name=$$(echo "$(SNAPSHOT_ID)" | tr 'A-Z_.' 'a-z--' | cut -c1-40); \
	kubectl -n training-data create configmap "drill-snapshot-$$name" --from-file=payload="$(CSV)" \
	  --from-file=publish_drill_snapshot.py=scripts/lab/publish_drill_snapshot.py --from-file=publish_drill_reports.py=scripts/lab/publish_drill_reports.py --dry-run=client -o yaml | kubectl apply -f - >/dev/null; \
	sed -e "s/@NAME@/$$name/g" -e "s/@SNAPSHOT_ID@/$(SNAPSHOT_ID)/" -e "s/@DRILL_ID@/$(DRILL_ID)/" -e "s/@SCRIPT@/$(or $(SCRIPT),publish_drill_snapshot.py)/" \
	  -e "s#@REPORT_PREFIX@#$(REPORT_PREFIX)#" -e "s/@REPORT_MODEL_VERSION@/$(REPORT_MODEL_VERSION)/" \
	  platform/ml/training-data-storage/snapshot-writer/publish-job.yaml | kubectl apply -f -; \
	kubectl -n training-data wait --for=condition=complete "job/publish-drill-snapshot-$$name" --timeout=180s && \
	kubectl -n training-data logs "job/publish-drill-snapshot-$$name"

.PHONY: k8s-airflow-monitoring-access
k8s-airflow-monitoring-access: ## Lab: the retraining DAG's MinIO identity may read monitoring reports and snapshots and write policy review packages (never snapshots)
	@bash scripts/lab/airflow_monitoring_access.sh
