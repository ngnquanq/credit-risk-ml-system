# Business intelligence: Superset dashboards in platform/analytics/superset (E-BI). Run on the lab host, or set
# BI_LAB_HOST=<ssh host> and BI_LAB_DIR=<repo path there> to run through ssh.
BI_DIR ?= platform/analytics/superset
BI_LAB_HOST ?=
BI_LAB_DIR ?= crs
# Prefix of every command: empty on the lab host itself, ssh + cd into the repo otherwise.
BI_SSH = $(if $(BI_LAB_HOST),ssh -o BatchMode=yes $(BI_LAB_HOST) cd $(BI_LAB_DIR) '&&' ,)


.PHONY: bi-up
bi-up: ## Build the Superset image, provision datasets, dashboards and roles, start it on loopback :18088
	@$(BI_SSH)bash $(BI_DIR)/start-lab.sh

.PHONY: bi-provision
bi-provision: ## Re-run only the idempotent provisioning (datasets, charts, dashboards, roles); no restart
	@$(BI_SSH)bash $(BI_DIR)/start-lab.sh --provision-only

.PHONY: bi-break-glass
bi-break-glass: ## Restart Superset with the local login form (Admin only); `make bi-up` returns to Keycloak SSO
	@$(BI_SSH)bash $(BI_DIR)/start-lab.sh --break-glass

.PHONY: bi-down
bi-down: ## Stop Superset (the metadata volume crs-superset-home is kept)
	@$(BI_SSH)docker stop crs-superset

.PHONY: bi-status
bi-status: ## Show the container, its health and the dashboards it serves
	@$(BI_SSH)sh -c "docker ps -a --filter name=crs-superset --format '{{.Names}} {{.Status}}'; curl -fsS http://127.0.0.1:18088/health && echo"

.PHONY: bi-identity-secret
bi-identity-secret: ## Add the superset client secret (SUPERSET_CLIENT_SECRET) to the keycloak-clients secret
	@test -n "$(SUPERSET_CLIENT_SECRET)" || (echo "SUPERSET_CLIENT_SECRET is required (see .env.example)" && exit 2)
	@kubectl create secret generic keycloak-clients -n identity --from-literal=superset="$(SUPERSET_CLIENT_SECRET)" --dry-run=client -o yaml | kubectl patch secret keycloak-clients -n identity --type=merge --patch-file=/dev/stdin

.PHONY: check-portal-images
check-portal-images: ## Fail when crs-applicant-portal:dev or crs-staff-portal:dev is not in the Minikube image store (skipped without minikube)
	@command -v minikube >/dev/null 2>&1 || { echo "minikube not found; skipping the portal image check"; exit 0; }; \
	images="$$(minikube -p $(MINIKUBE_PROFILE) image ls 2>/dev/null)"; \
	for image in crs-applicant-portal:dev crs-staff-portal:dev; do \
	  echo "$$images" | grep -q "$$image" || { echo "Image $$image is not in Minikube profile $(MINIKUBE_PROFILE): build it from portals/Dockerfile and load it first" >&2; exit 2; }; \
	done

.PHONY: k8s-portals
k8s-portals: check-portal-images ## Deploy both portals, the session Redis, ingresses and NetworkPolicies (needs both images in Minikube)
	@test -n "$(STAFF_PORTAL_CLIENT_SECRET)" || (echo "STAFF_PORTAL_CLIENT_SECRET is required" && exit 2)
	@test -n "$(APPLICANT_PORTAL_CLIENT_SECRET)" || (echo "APPLICANT_PORTAL_CLIENT_SECRET is required" && exit 2)
	kubectl apply -k portals/deploy/
	@kubectl create secret generic portal-secrets -n portals --from-literal=staff-portal="$(STAFF_PORTAL_CLIENT_SECRET)" --from-literal=applicant-portal="$(APPLICANT_PORTAL_CLIENT_SECRET)" --dry-run=client -o yaml | kubectl apply -f -
	kubectl -n portals rollout restart deploy/applicant-portal deploy/staff-portal
	kubectl -n portals rollout status deploy/applicant-portal --timeout=300s
	kubectl -n portals rollout status deploy/staff-portal --timeout=300s
