# loan-api

The Loan API, the decision recorder and the Kafka consumers. They share the audit, authz, identity, decisions, domain, infrastructure and workflows code, so they are one service built into two images (API; consumers and decision recorder).

- Code: `src/` (import names are unchanged: `domain`, `workflows`, `infrastructure`, `entrypoints`, ...)
- Schema: `schema/` holds the SQL that creates the operational database. It is idempotent, so applying it again is safe. The cluster ConfigMap is generated from it: `python scripts/render_db_init_configmap.py` (a unit test fails if they differ)
- Images: `Dockerfile` (API), `src/entrypoints/Dockerfile` (consumers and decision recorder)
- Image build details

  | Image | Dockerfile | Build context | Default command | Dependency source | Make target |
  |---|---|---|---|---|---|
  | `ngnquanq/credit-risk-api` | `services/loan-api/Dockerfile` | Repository root (`.`) | `python -m run` | `services/loan-api/requirements-api.txt` | `make build-api` |
  | `ngnquanq/credit-risk-consumers` | `services/loan-api/src/entrypoints/Dockerfile` | Repository root (`.`) | `python entrypoints/bureau_consumer.py` (the deployment overrides it per consumer and for the decision recorder) | `services/loan-api/src/entrypoints/requirements.txt` | `make build-consumers` |

  The two images install separate requirement files, so a library added to shared code must be added to both. Neither pins transitive dependencies with a lock file yet.
- Deploy: `deploy/` (API, decision recorder, audit verification CronJob)
- Contract it publishes: `contracts/openapi/loan-api.json` (`make contracts`)
- Test: `pytest tests/unit tests/integration`
- Run locally: `make local-ui-up`, then `make local-api`

## 1. Clean Architecture (New Structure)
The goal is to decouple business logic from frameworks.

### `domain/` (The Core)
- **Purpose**: Pure business logic and rules.
- **Dependencies**: None (Standard Library only).
- **Key Files**:
    - `entities/loan_application.py`: The `LoanApplication` entity and its `ApplicationStatus`.
    - `interfaces/`: Protocols/Abstract Base Classes for repositories and gateways.

### `workflows/` (The Orchestration)
- **Purpose**: Application-specific use cases. Defines *how* to execute a business process.
- **Dependencies**: `domain`.
- **Key Files**:
    - `submit_loan.py`: Orchestrates the loan submission process (Input -> Domain -> Persistence; Debezium publishes the committed row, [ADR-0019](../../docs/adr/0019-cdc-is-the-only-application-event-source.md)).
    - `dtos.py`: Data Transfer Objects for the workflows.

### `infrastructure/` (The Adapters)
- **Purpose**: Implement interfaces defined in `domain`. Talks to the outside world.
- **Dependencies**: `domain`, `workflows`, External Libraries (SQLAlchemy, Kafka, etc.).
- **Key Files**:
    - `persistence/postgres_loan_repo.py`: Saves entities to Postgres.
    - `external/bureau_client.py`: ClickHouse client for bureau lookups (used by the bureau consumer).
    - `external/dwh_client_ch.py`: ClickHouse client for the dbt marts (used by the DWH consumer).

---

### `infrastructure/persistence/models/` (Data Models)
- **Purpose**: Database definitions.
- **Key Files**: `sqlalchemy_models.py`, `pydantic_schemas.py`.

### `entrypoints/` (Driving Adapters)
- **Purpose**: Entry points that trigger the application.
- **Key Files**:
    - `api/`: The REST API (FastAPI).
        - `reviews.py`: manual review (claim, release, queue, decision); it owns the status reads, the row and advisory locks and the writes of that action.
        - `lookups.py`: application, latest-status and resource lookups shared by the route modules.
        - `intake.py`: application submission, idempotency and the intake transaction.
        - `main.py`: startup, middleware, applications, decisions and case routes.
    - `feature_consumer.py`: Kafka Consumer for DWH.
    - `bureau_consumer.py`: Kafka Consumer for Bureau.
    - `decision_recorder.py`: Records one automated decision per application from `hc.scoring`.

### `core/` (Shared Kernel)
- **Purpose**: Configuration, logging, database connection.
- **Schema check**: at startup the API compares the tables and columns the ORM declares with the database and logs every missing one (a migration in `schema/` that was not applied). `APP_SCHEMA_CHECK_STRICT=true` makes it refuse to start; it is off by default because the reduced local demo schema (`scripts/local/initdb`) lacks the later migrations.

Feast lives in [`services/feature-store`](../feature-store/README.md), training and serving in [`services/model-lifecycle`](../model-lifecycle/README.md) and [`services/scoring`](../scoring/README.md).

## Operating the API

- **Data contract.** `ApplicationSubmission` rejects unknown fields and checks every value against the domain: positive amounts with an upper bound, an applicant between 18 and 100 years old, employment starting after the 14th birthday and not in the future, closed enums that match the `CHECK` constraints of `loan_applications` (migration 001). A test compares the enums with the SQL, so a value the API accepts cannot be refused by the database (the lab run of 2026-12-02 returned 215 HTTP 500 of 15,000 because the API accepted `Renting` while the database only knows `Rented apartment`).
- **Submission retries.** Send the same `Idempotency-Key` and payload to replay the original ID for 24 hours. A replay returns `200` and `Idempotency-Replayed: true`. Reusing the key with a different payload during that window returns `409`. The random upload ids do not count: a retry that re-uploads the same document slots still replays, one that drops or adds a slot returns `409`. Keys stored before this rule hashed the ids, so an exact retry of such a request within its 24 hours returns `409` once, right after the deployment.
- **Upgrade order.** Apply [migration 021](schema/021_application_idempotency.sql) to existing operations databases before deploying the API revision. Use the database migration role, for example `psql -v ON_ERROR_STOP=1 -f services/loan-api/schema/021_application_idempotency.sql` with the target connection configured. The ConfigMap applies the schema during fresh PostgreSQL initialization.
- **Errors.** A database or storage failure that is the dependency's fault (pool exhausted, too many clients, server restarting, timeout, key service) is a `503` with `Retry-After: 5`. A check or not-null violation is a `422`, a duplicate customer a `409`. Anything else is a logged `500` with the stack.
- **Metrics.** `/metrics` on the pod port (ServiceMonitor `api-service`, not routed by the public ingress, which only forwards `/api/v1`): `crs_api_http_requests_total{route,code}` and `crs_api_http_request_seconds{route}`. The decision recorder serves `crs_submit_to_decision_seconds` on port 9102 (PodMonitor `decision-recorder`). The SLO rules read them: [SLOs](../../docs/runbooks/slo.md).
- **Connections.** PostgreSQL allows 100 connections and the HPA runs up to 6 replicas, so one replica holds at most 10 operational plus 5 audit connections (`APP_DATABASE_POOL_SIZE`, `APP_DATABASE_MAX_OVERFLOW`, `APP_AUDIT_POOL_SIZE`, `APP_AUDIT_MAX_OVERFLOW`) and waits 5 s for a free one (`APP_DATABASE_POOL_TIMEOUT`) before answering 503.
- **Rate limit.** The `api-gateway` Ingress limits each client address to 25 requests/s (burst 100, 50 open connections). The measured capacity of the 3 floor replicas is a stable 100 requests/s, so no single address can use more than a quarter. The portals call the API inside the cluster and are not limited. nginx answers 503 by default; set `limit-req-status-code: "429"` and `limit-conn-status-code: "429"` in the `ingress-nginx-controller` ConfigMap to get 429 (it is controller-wide, so the Keycloak limit then answers 429 too). nginx cannot add `Retry-After` without snippet annotations, which stay disabled, so each replica also sheds load itself: above `APP_MAX_IN_FLIGHT` (100) requests in progress it answers 429 with `Retry-After: 1` at once (`/health` and `/metrics` are exempt).
