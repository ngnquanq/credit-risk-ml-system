# Operational database backup (ops-postgres StatefulSet topology: dev, lab). The CloudNativePG topology uses Barman, see docs/runbooks/db-failover.md.
.PHONY: k8s-ops-db-backup k8s-ops-db-backup-now k8s-ops-db-restore-drill

k8s-ops-db-backup: ## Ops DB backup: role, MinIO bucket ops-db-backups (retention OPS_DB_BACKUP_RETENTION_DAYS, default 14), write-only identity, daily CronJob
	@bash scripts/lab/ops_db_backup_access.sh
	kubectl apply -f platform/storage/operational-db/backup/cronjob.yaml

k8s-ops-db-backup-now: ## Ops DB backup: run the CronJob once now and wait for it
	@name=ops-db-backup-manual-$$(date -u +%Y%m%d%H%M%S); \
	kubectl -n data-services create job --from=cronjob/ops-db-backup "$$name" && \
	kubectl -n data-services wait --for=condition=complete "job/$$name" --timeout=900s && \
	kubectl -n data-services logs "job/$$name" -c upload

k8s-ops-db-restore-drill: ## Ops DB DR drill: restore the latest backup into a scratch Postgres, verify, tear down (writes the drill report)
	@bash scripts/lab/ops_db_restore_drill.sh
