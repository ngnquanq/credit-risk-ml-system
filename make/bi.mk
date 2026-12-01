# Business intelligence: Superset dashboards in platform/analytics/superset (E-BI). Run on the lab host, or set
# BI_LAB_HOST=<ssh host> and BI_LAB_DIR=<repo path there> to run through ssh.
BI_DIR ?= platform/analytics/superset
BI_LAB_HOST ?=
BI_LAB_DIR ?= crs
# Prefix of every command: empty on the lab host itself, ssh + cd into the repo otherwise.
BI_SSH = $(if $(BI_LAB_HOST),ssh -o BatchMode=yes $(BI_LAB_HOST) cd $(BI_LAB_DIR) '&&' ,)

.PHONY: bi-up bi-provision bi-down bi-status bi-break-glass bi-identity-secret

bi-up: ## Build the Superset image, provision datasets, dashboards and roles, start it on loopback :18088
	@$(BI_SSH)bash $(BI_DIR)/start-lab.sh

bi-provision: ## Re-run only the idempotent provisioning (datasets, charts, dashboards, roles) in the running image
	@$(BI_SSH)docker exec crs-superset /app/.venv/bin/python /app/crs/provision.py

bi-break-glass: ## Restart Superset with the local login form (Admin only); `make bi-up` returns to Keycloak SSO
	@$(BI_SSH)bash $(BI_DIR)/start-lab.sh --break-glass

bi-down: ## Stop Superset (the metadata volume crs-superset-home is kept)
	@$(BI_SSH)docker stop crs-superset

bi-status: ## Show the container, its health and the dashboards it serves
	@$(BI_SSH)sh -c "docker ps -a --filter name=crs-superset --format '{{.Names}} {{.Status}}'; curl -fsS http://127.0.0.1:18088/health && echo"

bi-identity-secret: ## Add the superset client secret (SUPERSET_CLIENT_SECRET) to the keycloak-clients secret
	@test -n "$(SUPERSET_CLIENT_SECRET)" || (echo "SUPERSET_CLIENT_SECRET is required (see .env.example)" && exit 2)
	@kubectl create secret generic keycloak-clients -n identity --from-literal=superset="$(SUPERSET_CLIENT_SECRET)" --dry-run=client -o yaml | kubectl patch secret keycloak-clients -n identity --type=merge --patch-file=/dev/stdin
