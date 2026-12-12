# 3. Components

Component views exist only for containers whose behaviour is custom code. The same components, redrawn per question with one-way labelled arrows, are in [diagrams](../../diagrams/README.md#c3-components). Products such as Kafka, ClickHouse, Redis and MLflow are treated as black boxes.

## 3.1 Loan Application API

[Full Structurizr view · L3 API](images/L3-API.svg)

Clean Architecture: `entrypoints` → `workflows` → `domain` ports ← `infrastructure` adapters.

| Component | Responsibility | Notes |
|---|---|---|
| HTTP routes | Validate submissions, return application status and enforce access policy | Status reads the persisted decision and review timeline |
| Dependency wiring | Builds the repository and submission workflow per request | PostgreSQL commits drive CDC |
| SubmitLoanWorkflow | Persists the application and returns submitted status | The decision recorder updates the status asynchronously |
| Domain model and ports | Application entities and repository interface | Scoring and decision recording are separate processes |
| PostgresLoanRepository | Persists application records through SQLAlchemy | CDC streams the committed intake row |
| Decision recorder | Reads scoring and timeout events and persists a decision or queues manual review | Commits Kafka offsets after processing |
| Document storage adapter | Presigned PUT URLs | Path-sanitised, extension allow-list |
| Persistence models and session | ORM + Pydantic schemas | |
| Tracing setup | OTel, 10% sampling | |

## 3.2 Stream processing cluster (PyFlink)

[Full Structurizr view · L3 Flink](images/L3-Flink.svg)

| Job | Source | Sink | Key behaviour |
|---|---|---|---|
| `cdc_application_etl.py` | `loan_applications_cdc`: `debezium-json`, `schema-include=true`, `ignore-parse-errors=true`, group `flink-cdc-applications`, `earliest-offset` | `application_features`: `upsert-kafka`, key `raw` `sk_id_curr`, value `json` | Drops and recreates both tables on start. `ts = UNIX_TIMESTAMP()`, which is processing time, not event time. |
| `bureau_aggregation_etl.py` | `external_raw`: `format raw`, group `flink-bureau-aggregation` | `external_features`: `upsert-kafka` | One UDF call per payload returns about 60 features |

The lab has no durable checkpoints. Resubmitted jobs start at the configured Kafka startup mode. The `eks-oss` overlay stores Flink checkpoints and savepoints in in-cluster MinIO; `aws-managed` uses S3. The configured `s3://` URIs are also used by MinIO.

## 3.3 External bureau service and DWH features service

[Full Structurizr view · L3 bureau](images/L3-Bureau-Service.svg)
[Full Structurizr view · L3 DWH](images/L3-DWH-Service.svg)

Both services consume Debezium inserts and snapshots, fetch features from
ClickHouse and publish the output to Kafka. They disable auto-commit and
acknowledge records after successful delivery. Transient warehouse errors pause
and retry. The enrichment DLQ retains failures classified as permanent.

## 3.4 Feast stream materialiser

Three Kafka consumer groups poll bounded batches independently. Each writes
its feature view to the online store and registers the resulting arrivals
with the shared Redis readiness coordinator before committing offsets.
The coordinator tracks confirmed publication and the sweeper retries
pending readiness events or emits the hard timeout. See the
[readiness handoff](../../../03-handoff/E3-exactly-once-readiness.md).

## 3.5 Credit risk scoring service

| Component | Responsibility |
|---|---|
| Scoring routes | Validate direct requests and Knative events |
| Routing and bundle registry | Resolve champion and challenger versions and load their frozen preprocessing and feature contracts |
| Feast fetcher | Reuse the registry and fetch online values from Redis |
| Scoring engine and Triton client | Preprocess features, request inference by explicit model version, and collect TreeSHAP output |
| Policy and explainability | Apply decision bands and produce reason codes |
| CloudEvent response | Return the decision event to Knative for delivery to the decision recorder |

See the [Triton serving architecture](../../model-serving.md) for the request
path and promotion checks.

## 3.6 Training pipeline (Kubeflow)

The pipeline loads the training snapshot, tunes hyperparameters, and
trains and registers a model with an explicit feature set. Entity and target
columns are excluded from model input. Training exports a versioned bundle
with preprocessing, feature metadata and parity rows for the promoter.
See the [lineage handoff](../../../03-handoff/E7-model-lineage.md).

## 3.7 dbt project

[Full Structurizr view · L3 dbt](images/L3-dbt.svg)

Staging models are views, mart models are tables. All marts are customer grain (`GROUP BY SK_ID_CURR`), which is what lets the DWH service take row 0 of each mart.
