# C4 reader path and visual criteria

This note gives authors and reviewers the source-backed architecture and visual requirements for refining the C4 diagrams. Keep the Structurizr model and these code paths as the authority for what connects. Treat this handoff as a map of evidence and presentation constraints, not a source of new runtime claims.

## Reader path

Read the diagrams in this order:

1. **System context** — applicant and staff channels, credit-risk platform, external bureau and operating roles.
2. **Intake and identity** — portals, Keycloak, API authorization, PostgreSQL and document upload.
3. **Feature production** — committed application CDC fans out into independent application, bureau and warehouse feature branches.
4. **Readiness and scoring** — Feast writes online features and emits ready or timeout events; ready work enters Knative, scoring and Triton; outcomes go to the decision recorder.
5. **Human review and audit** — manual-review cases are resolved through staff APIs; authorization evidence and decision status have distinct persistence paths.
6. **Model lifecycle** — monitoring evidence can qualify an Airflow evaluation; an eligible candidate is trained and registered, and promotion separately reconciles model artifacts, Triton and scoring routing.
7. **Reporting and operations** — Airflow sync/build/publish, ClickHouse/dbt/Superset, telemetry, and deployment target differences.

The three feature branches run concurrently. Number their shared start and readiness join, and label each parallel branch A/B/C. Do not imply that bureau or warehouse enrichment must finish in a fixed order.

## Component evidence by domain

| Domain | Runtime components and connections | Primary code/config evidence |
| --- | --- | --- |
| Portals and identity | Applicant and staff Next.js BFFs use separate Keycloak realms and Redis-backed sessions. Portals send bearer tokens to the Loan API. The API validates issuer, audience, signature, roles and staff assurance before policy authorization. Applicant document bytes upload from the browser to object storage with a presigned request. | `portals/packages/auth/src/oidc.ts`, `session.ts`, `server.ts`; `portals/deploy/portals.yaml`; `platform/foundation/identity/realms/{customers,staff}.json`; `services/loan-api/src/entrypoints/api/security.py`, `access.py`; `services/loan-api/src/entrypoints/api/documents.py` |
| Loan API and decisions | API commits applications and status to operational PostgreSQL, protects identity separately, validates document references, serves review and override actions, and writes API audit events only when the audit database is configured. Debezium reads committed application changes. Decision recorder writes automated outcomes to the operational status log before committing Kafka offsets. | `services/loan-api/src/entrypoints/api/main.py`, `documents.py`, `overrides.py`, `dependencies.py`; `services/loan-api/src/decisions/recorder.py`, `status_log.py`; `services/loan-api/src/entrypoints/decision_recorder.py`; `services/loan-api/schema/` |
| CDC, streaming and features | PostgreSQL WAL → Debezium → `hc.applications.public.loan_applications`. Three independent branches produce `hc.application_features`, `hc.application_ext` through raw bureau data plus Flink aggregation, and `hc.application_dwh` from three ClickHouse marts. Feast consumes all three, materializes online features and coordinates ready/timeout events with Redis Lua. | `contracts/topics/topics.env`; `platform/foundation/integration/cdc/02-connector-init.yaml`; `services/stream-features/flink/jobs/{cdc_application_etl,bureau_aggregation_etl}.py`; `services/loan-api/src/entrypoints/{bureau_consumer,feature_consumer}.py`; `services/feature-store/feast_repo/{stream_processor,readiness}.py` |
| Scoring and decision recording | Ready events flow KafkaSource → Knative Sequence → `/v1/score-by-id`; scoring retrieves online features, loads versioned bundles, applies coverage and policy checks, calls Triton, and replies through KafkaSink. Feature timeout and exhausted scoring delivery become manual-review status. | `services/scoring/deploy/{kafka-source,scoring-sequence,kafka-sink,kafka-dlq-sink}.yaml`; `services/scoring/{app,engine,features,policy,triton}.py`; `services/loan-api/src/{entrypoints/decision_recorder.py,decisions/fallback.py,decisions/recorder.py}` |
| Training, promotion and drift | Monitoring writes evidence and metrics. Prometheus alert receiver can trigger Airflow evaluation. Airflow checks reports, feature contract, snapshot and new outcomes before a candidate submission. KFP registers the candidate in MLflow. Promotion separately verifies model artifacts and Triton parity before updating scoring routing. | `services/model-lifecycle/monitoring/`; `platform/foundation/observability/monitoring/{model-drift,alert-routing}/`; `services/warehouse-orchestration/{dags/evaluate_credit_retraining.py,retraining_logic.py}`; `services/model-lifecycle/{pipeline/pipeline.py,promoter/reconcile.py,validation/gate.py}`; `services/scoring/routing.py` |
| Warehouse, BI, platform and deployment | Operational reporting views feed Superset directly. Allowlisted status and decision feeds are synced into ClickHouse; Airflow coordinates sync/build/publish and dbt creates marts consumed by Superset. EKS OSS and AWS-managed targets differ in RDS/MSK/Redis use; ClickHouse, Flink and Debezium Connect remain in EKS for the AWS-managed design. | `services/warehouse-orchestration/dags/{status_history_bi,refresh_credit_warehouse}.py`; `ml_data_mart/scripts/decision_reporting_sync.py`; `ml_data_mart/models/`; `platform/analytics/superset/crs_bi/contract.py`; `platform/targets/{eks-oss,aws-managed}/`; `infra/terraform/targets/` |

## Claims the diagrams must qualify

| Claim to qualify | Source review finding | Diagram treatment |
| --- | --- | --- |
| Browser traffic uses HTTPS to applicant/staff portals | Portal ingress manifests have host rules but no explicit TLS stanza. Controller-wide behavior was not established. Keycloak ingress does configure TLS. | Label portal edge `HTTPS? verify ingress TLS` or show the uncertainty in a callout. Do not present TLS termination as verified. |
| Decision recorder writes into hash-chained audit database | Production entrypoint constructs the recorder without its optional audit callback. Automated outcomes are stored in the operational status log. | Remove the recorder → audit DB edge. Keep API audit writes as separately configured/optional. |
| Every API deployment has durable audit storage | API audit writer/reader configuration is optional and can fall back to log-only behavior. | Mark audit DB connection conditional and link the view note to configuration evidence. |
| Airflow always submits a candidate to KFP | The reviewed Airflow values set `KFP_DRY_RUN=true`; actual applied overrides were not established. | Label the edge as candidate submission when enabled, and call out dry-run configuration. |
| A firing drift alert immediately retrains | Two qualifying reports, eligible feature contract/snapshot and new labeled outcomes gate candidate submission. Registration does not itself promote a model. | Preserve separate alert, evidence gate, candidate registration and promotion steps. |
| Model monitoring `shift` and alert thresholds are identical | The report documents `shift` for PSI > 0.25, while the Prometheus rule fires at PSI ≥ 0.25. | Keep threshold semantics explicit in the model lifecycle view or notes. |
| Airflow is the only warehouse sync scheduler | Kubernetes CronJobs also exist for status sync. Docs require one scheduler to be suspended before Airflow is enabled; active cluster state is unknown. | Show both configured paths with a note that scheduler ownership is environment-dependent. |
| Superset is a Kubernetes workload | The reviewed lab startup uses Docker and loopback port forwards; production deployment is not established. | Treat Superset as an external/lab-hosted consumer unless a target-specific deployment proves otherwise. |
| Decision recorder appends to the audit chain | It persists decision/status rows in operational PostgreSQL. This is distinct from the API's optional audit database. | Name the store `Operational status history` and draw a separate optional API audit edge. |
| Full feature privacy separation is complete | The CDC job schema includes `code_gender` although the catalog calls it protected and offline-audit-only. The declared PII topic has no producer in the audited CDC job. | Do not imply all sensitive attributes are absent from the application feature stream. Add this as a review marker. |

These are source/configuration findings. They do not establish which workloads, overlays, grants or secrets are active in a live cluster. In particular, production portal TLS, audit DB wiring, dry-run overrides, scheduler ownership and serving policy configuration need environment evidence.

## C4 view inventory and layout requirements

Use the six runtime domains in this handoff as the C3 grouping. Map them to the seven explanatory chapters in `docs/architecture/components/README.md`, where security/recovery and platform/operations have their own walkthroughs. The workspace has focused component views for portals, API, Flink, bureau/DWH workers, Feast materialization, scoring, decision recording, Airflow, dbt, KFP and model promotion. Link those views from the relevant row or chapter. Keep the full C2 map as an index and route readers into focused views.

| C4 level | Purpose | Layout requirements |
| --- | --- | --- |
| C1 context | Who uses the platform and its main external dependencies. | One platform boundary, actor labels, relationship verbs and protocol where known. |
| C2 overview | Locate major runtime containers and data stores. | Group by reader domain. Avoid placing all topic names into the overview. Provide links to focused C2 flow slices. |
| C2 flow slices | Intake, feature readiness, scoring/recording, reporting, model lifecycle and operations. | Each should fit a landscape page. Keep main flow left-to-right, reserve separate lanes for side paths and failure outcomes. |
| C3 component views | Explain custom code inside one container. | Show only the selected container's components and external dependencies. Separate in-process calls from network calls. |
| Dynamic views | Explain execution order and branches. | Use Structurizr sequence numbering. Label concurrent feature branches A/B/C; mark conditional, retry and timeout paths. Do not number parallel branches as if sequential. |
| Deployment views | Compare lab, EKS OSS and AWS-managed placement. | Distinguish configured target topology from verified live deployment. Keep shared control plane and target-specific data plane visually distinct. |

Every rendered view must include its generated legend/key. Maintain a consistent color meaning across views, use a visible trust/environment boundary, avoid crossing or overlapping connectors, and keep edge labels short enough not to cover nodes. Use stable names for actors, topics, stores and services across C1–C3 and dynamic views. Where layout becomes crowded, split into focused views and add clear navigation between them.

## Validation before accepting visual revisions

- Structurizr validates the DSL and exports every view.
- Every view has its key/legend, readable labels, and a title that states its purpose.
- Dynamic flow numbering reflects execution order; parallel branches are visibly concurrent.
- Every relationship has a source in code, contract or deployment configuration. Conditional and unverified edges are labeled.
- SVGs fit the viewport without clipped legend or labels and remain readable when expanded.
- Run `python scripts/c4_export.py --check` after exported SVGs are regenerated.
