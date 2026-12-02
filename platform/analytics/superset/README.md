# CRS Lending BI (Superset)

Four dashboards, built as code, read-only, no personal data: **Credit operations**, **Credit risk and policy**, **Model stability**, **Governance**. The visual spec is the four approved artboards (header strip with the one-line question, freshness strip, at most six KPI tiles with value and denominator line, charts in the artboard order). Superset 6.0.0 runs on the lab host in Docker on loopback `:18088`.

## Layout

| Path | What it is |
|------|------------|
| `crs_bi/contract.py` | Every dataset and its columns (Postgres `reporting.*`, ClickHouse marts and `model_monitoring.*`) |
| `crs_bi/dashboards/*.py` | One module per dashboard: charts, layout, native filters, roles |
| `crs_bi/spec.py`, `palette.py` | Form-data builders, stable uuids, colour tokens |
| `crs_bi/access.py` | Keycloak role to Superset role mapping, viewer permissions, prepared branch RLS |
| `crs_bi/apply/`, `provision.py` | Idempotent writer, run inside the image (common, layout, objects, security) |
| `dashboard.css`, `fonts/` | Artboard styling; Inter woff2 served from the image (no Google Fonts) |
| `superset_config.py` | Keycloak SSO, feature flags, colour scheme |
| `start-lab.sh` | Applies reporting migrations 012-016 (each skipped when already applied), grants `superset_bi` and waits until every grant is live, builds, provisions, starts |

Every object has a uuid derived from its dashboard and key (`crs_bi/spec.py`), so renaming a chart, dataset or dashboard updates it in place. Provisioning twice changes nothing.

## Run (on the lab host, or through `BI_LAB_HOST`)

```sh
make bi-up            # image, datasets, dashboards, roles, container on 127.0.0.1:18088
make bi-provision     # rebuild the image and re-run only the provisioning; the running container is not restarted
make bi-status
make bi-down
make bi-break-glass   # local login form for the Admin account; `make bi-up` returns to SSO
ssh -N -L 18088:127.0.0.1:18088 laboratory
```

Open `http://localhost:18088/superset/dashboard/crs-credit-operations/` (`crs-risk-policy`, `crs-model-stability`, `crs-governance`).

## Sign-in

Keycloak realm `staff`, client `superset` (confidential, PKCE S256, `acr` must be `mfa`, same as the staff portal). Set `CRS_OIDC_ISSUER` (for example `https://auth.example/realms/staff`) before `make bi-up`; without it, or with `--break-glass`, only the local form runs. The client secret is `SUPERSET_CLIENT_SECRET` (`.env.example`): `make bi-identity-secret` stores it in `keycloak-clients`, Keycloak substitutes it into the realm at import, and `start-lab.sh` reads it from the cluster into the mode-600 `~/crs-logs/superset/credentials.env`. Realm roles arrive in the `roles` claim and are synced at every login:

| Keycloak role | Superset role | Dashboards |
|---------------|---------------|------------|
| underwriter | CRS Ops | Credit operations |
| risk_manager | CRS Risk | all four |
| model_owner | CRS Model | Model stability, Governance |
| auditor | CRS Audit | Governance |
| admin | Admin | all, plus SQL Lab |
| loan_officer and others | none (empty role `CRS No Access`) | none |

CRS roles can open their dashboards and use the native filters, and query only their datasets (`datasource access`). They cannot open SQL Lab, edit charts or datasets, or download CSV. The database connections are hidden from SQL Lab. A branch row-level-security filter exists with no role attached; attach a branch role to enable it.

Break-glass: the Admin account `crs-bi-admin` and its generated password live in `~/crs-logs/superset/credentials.env` (mode 600, never in Git or logs). `make bi-break-glass` switches the container to the local form.

## Data and definitions

Read-only database users: Postgres `crs_superset_reader` (only `reporting.*`, created by migration 012) and ClickHouse `superset_bi` (SELECT on the marts and `model_monitoring` tables listed in `start-lab.sh`). All times are UTC. Dashboards show the freshness of their source at the top.

- Rates show count and denominator. Percentiles over several days are decided-weighted averages of the daily values.
- Decision outcomes in Postgres are the automated recommendations; human final dispositions and overrides come from the ClickHouse override matrix.
- PSI and CSI thresholds (0.10 investigate, 0.25 act) are drawn as reference lines and mirror `model_monitoring.reporting_thresholds`; the override and scoring-unavailable thresholds are marked proposed until agreed.
- The governance override log needs `reporting.override_log` (not in the first contract); the chart is skipped while the view is missing. "Decisions with full evidence" and "Audit hash chain" are not published to BI yet and show a note.

The lab uses SQLite for Superset metadata. A shared deployment needs a persistent metadata database, managed secrets and TLS first.
