# Component guide

Follow the platform from deployed configuration into runtime code and durable state. Each chapter contains a code walkthrough with entry points, configuration, design rationale and failure effects. Source links describe implemented behavior. The [release evidence](../../03-handoff/current-state.md) records what was exercised in the lab.

1. [Intake, identity and review](intake.md)
2. [CDC, streaming and feature readiness](streaming.md)
3. [Scoring and decision recording](scoring.md)
4. [Warehouse, reporting and business impact](reporting.md)
5. [Training, promotion and drift](model-lifecycle.md)
6. [Security, audit and recovery](security-recovery.md)
7. [Platform, deployment and operations](platform-operations.md)

## Runtime contracts at a glance

| Producer | Consumer | Trigger and payload | Mode |
| --- | --- | --- | --- |
| Applicant or staff portal | Loan API | Authorized request with application inputs | HTTP |
| Loan API | PostgreSQL | Valid application committed | Transaction |
| PostgreSQL via Debezium | Kafka | Committed change in the application topic | CDC |
| Kafka | Flink and enrichment workers | Committed application event starts three independent feature paths | Events |
| Feature producers | Feast materializer | Application, bureau and internal-history feature messages | Events |
| Readiness coordinator | Knative or recorder | Ready dispatches scoring; hard timeout reaches the recorder | Events |
| Scoring service | Triton | Ordered inputs for a routed model version | Inference call |
| Knative KafkaSink | Decision recorder | Outcome from the scoring response; dead-letter path supplies failures | Events |
| Decision recorder | PostgreSQL | Durable status update before Kafka offset commit | Transaction |
| Ops-db and decision sources | Airflow and dbt | Scheduled sync, validation and publication | Batch |
| ClickHouse and ops-db | Superset | Published marts and operational reporting views | Read |
| Model monitoring | Airflow retraining evaluation | Drift evidence triggers eligibility and snapshot checks | Workflow |
| Training pipeline | MLflow | Candidate artifacts, metrics and lineage | Registration |
| MLflow via promoter | Triton and scoring routing | Validated serving artifacts and active version selection | Reconciliation |

## Trace the outcomes

| Case | Expected boundary |
| --- | --- |
| Successful application | Ready event, scoring outcome and persisted automated decision. |
| Feature timeout | Recorder writes manual review without waiting for a score. |
| Failed scoring delivery | Exhausted retries reach the dead-letter path and the recorder routes to manual review. |
| Duplicate event | Delivery can repeat; persistence protects one automated decision per application. |
| Delayed BI publication | The transactional outcome can already be present while dashboard freshness falls behind. |
| Drift with insufficient eligible labels | Airflow records the gate outcome; candidate submission stays blocked. |

[Kafka topic names](../../../contracts/topics/topics.env) · [Codebase guide](../codebase-guide.md) · [Deployment evidence](../../03-handoff/delivery-reconciliation.md)
