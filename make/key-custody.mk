# Key custody (docs/security/key-management.md O1, O4, O5). Run on a host with kubectl access to the cluster.

.PHONY: k8s-key-backup
k8s-key-backup: ## Encrypted offline backup of the PII KEKs and HMAC key: RECIPIENT=<public key pem> OUT=<new file>
	@test -n "$(RECIPIENT)" -a -n "$(OUT)" || (echo "usage: make k8s-key-backup RECIPIENT=pub.pem OUT=keys.crskeys" && exit 2)
	@bash scripts/security/backup_keys.sh --recipient "$(RECIPIENT)" --out "$(OUT)"

.PHONY: k8s-key-restore-drill
k8s-key-restore-drill: ## Throwaway key pair, backup, restore to a temp dir, decrypt a sample, report in reports/drills/
	@bash scripts/security/restore_drill.sh --report-dir reports/drills

.PHONY: k8s-keycloak-master-events
k8s-keycloak-master-events: ## Turn on admin and login events for the Keycloak master realm (idempotent)
	@bash scripts/security/enable_master_admin_events.sh

.PHONY: k8s-signing-key-rotation
k8s-signing-key-rotation: ## Install the (suspended) CronJob that adds a token signing key every 6 months
	@bash scripts/security/copy_rotation_admin_secret.sh
	@kubectl apply -k services/loan-api/deploy/key-rotation
