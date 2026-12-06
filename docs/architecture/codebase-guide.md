# Codebase guide

This guide follows the credit decision from submission to reporting, then maps the remaining repository areas to their responsibilities. Start with the [C4 context and containers](c4/docs/02-context-and-containers.md) for system boundaries and [runtime sequences](c4/docs/04-runtime-sequences.md) for message-by-message behavior.

For component internals, handoffs and failure impact, start with the [component guide](components/README.md).

## Follow an application

```mermaid
flowchart TD
    A([Applicant]) -->|1. Submit through portal| B[Loan API]
    B -->|2. Commit application| C[(Ops PostgreSQL)]
    C -->|3. CDC via Debezium and Kafka| D[Flink]
    D -->|4. Materialize and check readiness| E[Feast and Redis]
    E -->|5. Feature-ready event via Knative| F[Scoring service]
    F -->|6. Inference on routed versions| G[Triton]
    G -->|7. Scores and explanations| F
    F -->|8. Emit decision| H[Loan API decision recorder]
    H -->|9. Persist decision and status| C
    C -->|10. Sync reporting history| I[Airflow and dbt]
    I -->|11. Publish marts| J[(ClickHouse)]
    J -->|12. Read aggregate data| K[Superset]
    C -.->|Read operational reporting views| K
    L([Staff reviewer]) -.->|Conditional review via staff portal| B
```

Rounded nodes are actors. Cylinders are stores. Numbered arrows show the order within each path. Reporting runs asynchronously after the decision. Dashed arrows show secondary paths. Staff review applies when policy routes a case for manual review.

| Stage | Where to read the implementation | What to trace |
| --- | --- | --- |
| Intake and review | [Portals](../../portals), [API entry point](../../services/loan-api/src/entrypoints/api/main.py), [API schemas and migrations](../../services/loan-api/schema) | Applicant and staff BFFs, API authorization, application lifecycle, document upload and review. |
| CDC and features | [Streaming bootstrap](../../services/stream-features/bootstrap), [Flink jobs](../../services/stream-features/flink/jobs), [Feast repository](../../services/feature-store/feast_repo), [feature catalog](../../contracts/feature_catalog) | Database changes enter Kafka through Debezium. Flink derives application and bureau features. Feast serves online features and the streaming path emits readiness. |
| Inference and policy | [Scoring app](../../services/scoring/app.py), [engine](../../services/scoring/engine.py), [policy](../../services/scoring/policy.py), [Triton adapter](../../services/scoring/triton.py) | Scoring resolves the routed bundle and feature order, preprocesses online data, invokes an explicit Triton version, and applies decision policy. Challenger output is shadow evidence. |
| Decision and audit | [Loan API packages](../../services/loan-api/src), [topic contracts](../../contracts/topics), [reason codes](../../contracts/reason-codes) | Follow decision consumption, application status persistence, the staff review path, audit records and erasure by data ownership. |
| Reporting | [Airflow DAGs](../../services/warehouse-orchestration/dags), [dbt marts](../../ml_data_mart/models), [Superset implementation](../../platform/analytics/superset) | Scheduled synchronization of status history and decision evidence. Superset reads aggregate views in ops-db and ClickHouse. |

## Follow a model version

1. Review the feature definitions and shared [preprocessing code](../../libs/preprocessing). Research and exploratory training live under [notebooks](../../notebook).
2. Read [training and registration](../../services/model-lifecycle/training) and the [Kubeflow pipeline](../../services/model-lifecycle/pipeline). Training registers metrics and artifacts in MLflow, including lineage for supported runs.
3. Read the [validation gates](../../services/model-lifecycle/validation), [promoter](../../services/model-lifecycle/promoter) and [scoring bundle checks](../../services/scoring/bundles.py). Each version carries its own ordered feature definition. Feature changes require a new candidate and corresponding evidence.
4. Read [model monitoring](../../services/model-lifecycle/monitoring), [reference publication](../../services/model-lifecycle/reporting-publish) and [Airflow retraining evaluation](../../services/warehouse-orchestration/dags/evaluate_credit_retraining.py). Drift investigation, candidate training, validation and promotion are distinct steps. See the [lab drift and retraining drill](drift-retraining-evidence.md).

## Repository map

| Area | Responsibility |
| --- | --- |
| [contracts](../../contracts) | OpenAPI, Kafka message contracts, telemetry schemas, policy, feature catalog and reason codes. |
| [libs](../../libs) | Shared preprocessing, observability, AWS configuration and transport security. |
| [services](../../services/README.md) | Loan workflows, streaming features, feature store, scoring, model lifecycle and Airflow orchestration. |
| [portals](../../portals) | Applicant and staff applications, shared UI, API clients and authentication. |
| [ml_data_mart](../../ml_data_mart) | dbt transformations for the analytical warehouse and BI marts. |
| [platform](../../platform) | Kubernetes manifests, shared configuration, overlays, foundation services, operational and object storage, ML infrastructure and analytics. |
| [infra](../../infra) | Terraform targets and modules, AWS Emulator startup and compatibility probes. |
| [Makefile](../../Makefile), [make](../../make), [scripts](../../scripts) | Developer and operator commands, bootstrap, release smoke, parity and restore drills. |
| [tests](../../tests), [CI workflows](../../.github/workflows), [security](../../security) | Unit and integration checks, build and architecture gates, security tests and supporting assets. |
| [notebook](../../notebook), [assets](../../assets) | Research notebooks and supporting diagrams and figures. Local drill output lives in the ignored `reports/` directory. |
| [docs](../README.md) | Business objectives, product epics, architecture and ADRs, handoff records, release gates and runbooks. |

## Operate and verify

- [Deployment environments](environments.md) explains the target and environment matrix. [Test environment runbook](../03-handoff/test-env-runbook.md) covers the Minikube and emulator lab.
- [Configuration and secrets](../security/configuration-and-secrets.md) and [key management](../security/key-management.md) cover credentials, TLS and key handling. [Threat model](../security/threat-model.md) records security boundaries.
- [Runbooks](../runbooks/README.md) connect operational symptoms to actions. Grafana covers metrics and alerts, Kibana covers operational logs, and Superset covers operations, model stability, portfolio policy and governance.
- [Current state and release evidence](../03-handoff/current-state.md) records verified lab behavior and outstanding acceptance work.
