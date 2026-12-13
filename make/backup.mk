# Operational database backup (ops-postgres StatefulSet topology: dev, lab). The CloudNativePG topology uses Barman, see docs/runbooks/db-failover.md.

.PHONY: k8s-ops-db-backup
k8s-ops-db-backup: ## Ops DB backup: role, MinIO bucket ops-db-backups (retention OPS_DB_BACKUP_RETENTION_DAYS, default 14), write-only identity, daily CronJob
	@bash scripts/lab/ops_db_backup_access.sh
	kubectl apply -f platform/storage/operational-db/backup/cronjob.yaml

.PHONY: k8s-ops-db-backup-now
k8s-ops-db-backup-now: ## Ops DB backup: run the CronJob once now and wait for it
	@name=ops-db-backup-manual-$$(date -u +%Y%m%d%H%M%S); \
	kubectl -n data-services create job --from=cronjob/ops-db-backup "$$name" && \
	kubectl -n data-services wait --for=condition=complete "job/$$name" --timeout=900s && \
	kubectl -n data-services logs "job/$$name" -c upload

.PHONY: k8s-ops-db-restore-drill
k8s-ops-db-restore-drill: ## Ops DB DR drill: restore the latest backup into a scratch Postgres, verify, tear down (writes the drill report)
	@bash scripts/lab/ops_db_restore_drill.sh

CNPG_VERSION ?= 1.24.1

.PHONY: k8s-ops-db-ha
k8s-ops-db-ha: k8s-cnpg-operator ## Operational DB on CloudNativePG with WAL archiving to MinIO
	kubectl apply -f platform/storage/operational-db/03-db-init.yaml
	kubectl apply -f platform/storage/operational-db/ha/ops-db-cnpg.yaml
	kubectl wait --for=condition=Ready cluster/ops-db -n data-services --timeout=600s

.PHONY: k8s-cnpg-operator
k8s-cnpg-operator: ## Install the CloudNativePG operator (E11/E15 databases)
	kubectl apply --server-side -f https://raw.githubusercontent.com/cloudnative-pg/cloudnative-pg/release-1.24/releases/cnpg-$(CNPG_VERSION).yaml
	kubectl rollout status deployment/cnpg-controller-manager -n cnpg-system --timeout=180s

.PHONY: k8s-app-db-roles
k8s-app-db-roles: ## Provision the least-privilege database roles of the API and the decision recorder (after the schema, before they deploy)
	@test -n "$$API_DB_PASSWORD" -a -n "$$RECORDER_DB_PASSWORD" || (echo "API_DB_PASSWORD and RECORDER_DB_PASSWORD are required (see .env.example)." && exit 2)
	@kubectl create secret generic app-db-secrets -n data-services --from-literal=API_DB_PASSWORD="$$API_DB_PASSWORD" --from-literal=RECORDER_DB_PASSWORD="$$RECORDER_DB_PASSWORD" --dry-run=client -o yaml | kubectl apply -f -
	@job=$$(kubectl create -f platform/storage/operational-db/app-roles-job.yaml -o name) && kubectl wait -n data-services --for=condition=complete "$$job" --timeout=120s

.PHONY: k8s-cdc
k8s-cdc: ## Provision the CDC role and reconcile the Debezium connector
	@test -n "$$CDC_DB_PASSWORD" || (echo "CDC_DB_PASSWORD is required (see .env.example)." && exit 2)
	@printf '%s' "$$CDC_DB_PASSWORD" | kubectl create secret generic cdc-db-secrets -n data-services --from-file=CDC_DB_PASSWORD=/dev/stdin --dry-run=client -o yaml | kubectl apply -f -
	kubectl apply -k platform/foundation/integration/cdc/
	$(MAKE) k8s-cdc-register

.PHONY: k8s-cdc-register
k8s-cdc-register:
	@job=$$(kubectl create -f platform/storage/operational-db/cdc-role-job.yaml -o name) && kubectl wait -n data-services --for=condition=complete "$$job" --timeout=120s
	kubectl delete job cdc-connector-init -n data-services --ignore-not-found
	kubectl rollout restart deployment/debezium-connect -n data-services
	kubectl rollout status deployment/debezium-connect -n data-services --timeout=180s
	kubectl apply -f platform/foundation/integration/cdc/02-connector-init.yaml
	kubectl wait -n data-services --for=condition=complete job/cdc-connector-init --timeout=180s
	PYTHON="$(PYTHON)" bash scripts/wait-cdc-connector.sh

.PHONY: k8s-pgbouncer
k8s-pgbouncer: ## Deploy PgBouncer connection pooler in front of ops-postgres
	@test -n "$(OPS_DB_PASSWORD)" || (echo "OPS_DB_PASSWORD is required. Copy .env.example to .env or export it." && exit 2)
	@echo "Deploying PgBouncer..."
	@OPS_DB_PASSWORD="$(OPS_DB_PASSWORD)" OPS_DB_HOST_ENDPOINT="$(OPS_DB_HOST_ENDPOINT)" $(PYTHON) -c 'import hashlib, os, pathlib; password = os.environ["OPS_DB_PASSWORD"]; digest = "md5" + hashlib.md5((password + "ops_admin").encode()).hexdigest(); template = pathlib.Path("platform/storage/operational-db/05-pgbouncer-config.yaml.template").read_text(); print(template.replace("<set-via-OPS_DB_PASSWORD>", password).replace("<set-via-OPS_DB_PASSWORD_MD5>", digest).replace("<set-via-OPS_DB_HOST>", os.environ["OPS_DB_HOST_ENDPOINT"]))' | kubectl apply -f -
	kubectl apply -f platform/storage/operational-db/06-pgbouncer.yaml
	@echo "Waiting for PgBouncer to be ready..."
	kubectl rollout status deployment/ops-pgbouncer -n data-services --timeout=120s
	@echo "PgBouncer deployed (ops-pgbouncer.data-services:6432)"
	@echo "Port-forward: kubectl port-forward -n data-services svc/ops-pgbouncer 6432:6432"

.PHONY: k8s-ops-db-ha-prod
k8s-ops-db-ha-prod: ## Prod (eks-oss): operational DB on CloudNativePG with backups to S3 through the pod IRSA role (needs rendered irsa)
	@test "$(ENV)" = prod || (echo "k8s-ops-db-ha-prod needs ENV=prod" >&2 && exit 2)
	@test -f platform/targets/eks-oss/rendered/irsa/kustomization.yaml || (echo "Render the prod target first: make target-eks-oss-render ENV=prod" >&2 && exit 2)
	@$(PYTHON) scripts/check-render-provenance.py platform/targets/eks-oss/rendered --target eks-oss --env prod --object-store minio
	@kubectl get crd clusters.postgresql.cnpg.io >/dev/null || (echo "Install the operator first: make k8s-cnpg-operator" >&2 && exit 2)
	kubectl kustomize --load-restrictor LoadRestrictionsNone platform/targets/eks-oss/cnpg | kubectl apply -f -
	kubectl -n data-services get cluster ops-db
