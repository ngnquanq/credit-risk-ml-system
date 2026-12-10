# 4. Runtime sequences

Each sequence below matches a Structurizr dynamic view (`D1` … `D8`). The dynamic views show *which* elements take part. The Mermaid diagrams add the detail a dynamic view cannot show: payloads, consumer groups, retries, alternatives and failure branches. Steps marked ⚠ link to a finding in [07-findings.md](07-findings.md).

| # | Flow | Dynamic view | Trigger |
|---|---|---|---|
| S1 | Submit an application | `D1-Submit-Application` | Applicant presses Submit |
| S2 | CDC fan-out and feature engineering | `D2-Feature-Engineering` | Row committed in PostgreSQL |
| S3 | Score an application | `D3-Score-Application` | `hc.feature_ready` event |
| S4 | Upload a document | `D4-Upload-Document` | Applicant attaches a file |
| S5 | Warehouse bootstrap and training snapshot | `D5-Warehouse-Bootstrap` | `make k8s-load-dwh`, `k8s-dbt`, `k8s-export-training-snapshot` |
| S6 | Train and register (two paths) | `D6-Train-and-Register` | Data scientist |
| S7 | Promote a model to serving | [Triton promotion sequence](../../model-serving.md#one-promotion) | MLflow alias changes |
| S8 | Predictor cold start | [Serving runbook](../../model-serving.md#operator-runbook) | New scoring revision |
| S9 | End-to-end load test | (sequence diagram only) | `run_e2e_load_test.sh` |

---

## S1. Submit an application

```mermaid
sequenceDiagram
    autonumber
    actor A as Applicant
    participant P as Applicant portal
    participant R as Loan API
    participant PG as PostgreSQL
    participant D as Debezium
    participant K as Kafka
    A->>P: Submit application
    P->>R: Authenticated POST /api/v1/applications
    R->>R: Authorize and validate submission
    R->>PG: Insert and commit application
    R-->>P: 201 with application ID and submitted status
    D->>PG: Read committed change from WAL
    D->>K: Publish application CDC event
    P->>R: Poll application status
    R->>PG: Read the persisted timeline
    R-->>P: Return the current decision and applicant-visible reasons
```

Once PostgreSQL commits, the portal may show submitted status while Debezium
catches up. See the [decision delivery handoff](../../../03-handoff/E5-decision-delivery.md)
for idempotency, fallback and status visibility.

## S2. CDC fan-out and feature engineering

```mermaid
sequenceDiagram
    autonumber
    participant PG as PostgreSQL WAL
    participant DBZ as Debezium connector
    participant T0 as hc.applications.public.loan_applications
    participant FC as Flink CDC job
    participant BS as Bureau service
    participant CHX as ClickHouse application_external
    participant TR as hc.application_ext_raw
    participant FB as Flink bureau job
    participant DS as DWH service
    participant CHM as ClickHouse application_mart
    participant TA as hc.application_features
    participant TE as hc.application_ext
    participant TD as hc.application_dwh
    participant FS as Feast materialiser
    participant RD as Redis
    participant TF as hc.feature_ready

    DBZ->>PG: logical replication slot debezium_slot (pgoutput)
    PG-->>DBZ: INSERT on public.loan_applications
    DBZ->>T0: envelope {schema, payload: {before: null, after: row, op: c, source, ts_ms}}

    par Applicant features
        FC->>T0: poll (group flink-cdc-applications)
        FC->>FC: safe_parse_decimal, days_birth = birth - created (negative)
        FC->>FC: days_employed = start - created or the missing-employment sentinel
        FC->>FC: document_flag(document_id_2..21), ts = UNIX_TIMESTAMP()
        FC->>TA: upsert key=sk_id_curr
    and Bureau features
        BS->>T0: consume(50) (group external-bureau-service, manual commit)
        BS->>CHX: SELECT * FROM bureau WHERE SK_ID_CURR = id
        CHX-->>BS: bureau rows
        BS->>CHX: SELECT * FROM bureau_balance WHERE SK_ID_BUREAU IN (...)
        BS->>CHX: SELECT * FROM external_score WHERE SK_ID_CURR = id LIMIT 1
        BS->>TR: {sk_id_curr, bureau[], bureau_balance[], external_scores{}, ts} + traceparent
        FB->>TR: poll (group flink-bureau-aggregation, format raw)
        FB->>FB: aggregate_bureau_features() gives ~60 BUREAU_* (2nd implementation) ⚠F-02
        FB->>TE: upsert key=sk_id_curr
    and Internal history features
        DS->>T0: consume(50) (group dwh-features-service, manual commit)
        DS->>CHM: SELECT * FROM mart_previous_application / mart_pos_cash_balance / mart_credit_card_balance WHERE SK_ID_CURR = id
        DS->>DS: flatten row 0 of each mart, every column (None if missing)
        DS->>TD: {sk_id_curr, ts, PREV_*, POS_*, CC_*}
    end

    par per source (application, external, dwh)
        FS->>TA: poll (feast-materializer-application)
        FS->>TE: poll (feast-materializer-external)
        FS->>TD: poll (feast-materializer-dwh)
    end
    loop bounded batch per source
        FS->>RD: Write features to online store
        FS->>RD: Register arrivals with readiness coordinator
        opt Final required feature group arrives
            FS->>TF: Publish feature_ready and confirm delivery
        end
        FS->>FS: Commit processed Kafka offsets
    end
```

The readiness sweeper retries unconfirmed ready events and emits
`hc.feature_timeout` for applications missing groups at the hard deadline.

## S3. Score an application

```mermaid
sequenceDiagram
    autonumber
    participant F as hc.feature_ready
    participant K as Knative KafkaSource and Sequence
    participant S as Scoring service
    participant R as Feast online store
    participant T as Triton
    participant D as Decision recorder
    participant P as PostgreSQL
    F->>K: Feature-ready event
    K->>S: POST /v1/score-by-id
    S->>R: Fetch model inputs
    S->>T: Request probability and TreeSHAP by explicit model version
    T-->>S: Inference output
    S-->>K: CloudEvent with decision or manual-review fallback
    alt Successful delivery
        K->>D: hc.scoring
    else Retry budget exhausted
        K->>D: hc.scoring.dlq
    end
    D->>P: Persist decision or route to manual review
```

The decision recorder also handles `hc.feature_timeout`. See the
[scoring request flow](../../model-serving.md#one-scoring-request) and
[decision handoff](../../../03-handoff/E5-decision-delivery.md).

## S4. Upload a document

```mermaid
sequenceDiagram
    autonumber
    actor A as Applicant
    participant UI as Next.js applicant portal (Keycloak sign-in)
    participant API as Loan Application API
    participant S3 as MinIO loan-documents

    A->>UI: choose file + document type (2..21)
    UI->>API: POST /api/v1/presigned-url {sk_id_curr, document_type, file_extension}
    API->>API: validate type and extension (pdf, jpg, jpeg, png), sanitise sk_id_curr
    API->>S3: presigned_put_object(loan-documents, {sk}/{folder}/doc_uuid.ext, expiry)
    API-->>UI: {upload_url, document_id}
    UI->>S3: PUT bytes to upload_url (from the pod, not the browser)
    S3-->>UI: 200
    UI->>API: POST /api/v1/applications with document_ids {document_id_N: doc_...}
    Note over API: Stored as document_id_N, becomes flag_document_N in the Flink CDC job. The document content is never read.
```

## S5. Warehouse bootstrap and training snapshot

```mermaid
sequenceDiagram
    autonumber
    actor E as Platform engineer
    participant MK as minikube mount
    participant J1 as Job clickhouse-init-schema
    participant J2 as Job clickhouse-load-data
    participant CH as ClickHouse
    participant DBT as Job dbt-transform
    participant TM as training-minio

    E->>MK: make k8s-load-dwh mounts ./data at /mnt/data (uid 101)
    E->>J1: apply 02-clickhouse-init.yaml
    J1->>CH: CREATE DATABASE application_dwh, application_external (+ otel tables in default)
    E->>J2: apply
    loop each CSV
        J2->>J2: clickhouse-local DESCRIBE file() infers the schema
        J2->>CH: CREATE TABLE ... ENGINE = MergeTree() ORDER BY tuple() ⚠F-09
        alt table already has rows
            J2->>J2: skip
        else empty
            J2->>CH: INSERT ... FORMAT CSVWithNames (stdin stream)
        end
    end
    E->>MK: unmount
    E->>DBT: make k8s-dbt
    DBT->>CH: staging views, then mart tables in application_mart
    E->>CH: make k8s-export-training-snapshot
    CH->>TM: INSERT INTO FUNCTION s3(.../ds=2025-09-19/loan_applications.csv) SELECT mart_application JOIN mart_application_train
    Note over TM: Application columns and TARGET only. No bureau, previous, POS or CC features ⚠F-08
```

## S6. Train and register

```mermaid
sequenceDiagram
    autonumber
    actor DSC as Data scientist
    participant WS as Workstation scripts
    participant KFP as Kubeflow Pipelines
    participant RAY as RayCluster
    participant TM as training-minio
    participant ML as MLflow
    participant MA as MLflow MinIO

    rect rgb(235, 242, 255)
    Note over DSC,MA: Path A, local (the README path, produces the 24-feature model)
    DSC->>WS: python services/model-lifecycle/training/model_pipeline.py
    WS->>WS: 5-fold CV, Optuna TPE (XGBoost vs CatBoost), calibration, PR-curve threshold
    WS-->>DSC: data/best_model_config.json
    DSC->>WS: train_register.py --data complete_feature_dataset.csv --config ... --stage Production
    WS->>WS: stratified 80/20, ClipQuantiles + SimpleImputer + OrdinalEncoder + XGBClassifier
    WS->>WS: AUC, AUC-PR, Brier, ECE, precision, recall, F1 at threshold
    WS->>ML: log_params, log_metric, log_model(registered_model_name=credit_risk_model)
    WS->>MA: model/ + feast_metadata.yaml (selected_features, mapping, model_signature)
    opt --stage
        WS->>ML: transition_model_version_stage(version, Production)
    end
    end

    rect rgb(240, 250, 240)
    Note over DSC,MA: Path B, Kubeflow
    DSC->>KFP: run training_pipeline.yaml (training_param.yaml)
    KFP->>TM: fetch_minio_snapshot
    KFP->>RAY: ray_tune_hyperparams (ASHA, 5 dimensions; in-pod Ray if no ray_address)
    KFP->>KFP: train_and_register selects model inputs from the configured feature set
    KFP->>KFP: 1000-sample bootstrap CIs
    KFP->>ML: register + stage
    KFP->>MA: model + feast_metadata.yaml
    end
```

## S7. Promote a model to serving

The promoter reconciles the MLflow champion and challenger aliases,
validates the versioned bundle, loads the Triton version, and checks score
and SHAP parity before publishing the routing ConfigMap. Follow the
[promotion sequence](../../model-serving.md#one-promotion) for rejection and
rollback behavior.

## S8. Predictor cold start

The scoring factory configures structured logs and tracing, initializes
Feast and the bundle registry, and watches the routing ConfigMap. Requests
use the configured champion and explicit Triton version. While the champion
or required features are unavailable, scoring returns a manual-review
decision. See the [serving runbook](../../model-serving.md#operator-runbook).

## S9. End-to-end load test

```mermaid
sequenceDiagram
    autonumber
    actor E as Platform engineer
    participant L as Locust workers
    participant PB as PgBouncer :6432
    participant PG as PostgreSQL
    participant PIPE as CDC, features, scoring (S2, S3)
    participant TS as hc.scoring / hc.scoring.dlq
    participant M as capture scripts

    E->>M: snapshot cAdvisor, KafkaChannel offsets
    E->>L: USERS=10 SPAWN_RATE=2 RUN_TIME=3m
    loop each user task
        L->>PB: INSERT INTO loan_applications (psycopg2 pool 5..20)
        PB->>PG: session-pooled insert (p95 3 ms)
    end
    Note over L,PG: Historical direct-to-database load test, before the authenticated portal path was measured
    PG-->>PIPE: WAL, then S2 and S3
    PIPE->>TS: decisions
    L->>TS: per-worker consumer group, correlate by sk_id_curr, record E2E latency
    E->>M: end snapshot gives CFS throttling, restarts, channel lag
    Note over E,M: Last run: 5,458 inserts, 5,198 feature_ready, 912 scoring (17.5%), 0 DLQ
```

## Failure-mode summary

| Component fails | Immediate effect | Data loss? | Recovery |
|---|---|---|---|
| API pod | 1 of 2 replicas serves | No | K8s restart |
| PostgreSQL | Submissions fail (500) | No (PVC) | StatefulSet restart. The Debezium slot holds the WAL. |
| Debezium | Events stop | No (slot retains the WAL; disk grows) | Restart. Resumes from the slot. |
| Kafka broker (RF 1) | Everything stops | Possible (single replica) | Restart. Producers retry. |
| Flink job | No `hc.application_features` / `hc.application_ext` | No, but full replay from earliest on restart (no checkpoints) | Re-submit Job |
| Bureau / DWH service mid-batch | Batch partly produced | Uncommitted messages are eligible for replay | Resume the consumer group and check enrichment lag |
| Feast materialiser mid-batch | Write or readiness coordination interrupted | Uncommitted records are eligible for replay | Resume the consumer group and inspect readiness lag |
| Redis | Features and coordination lost (no persistence) | **Yes** | Re-run the pipeline for affected ids |
| Predictor 5xx | 3 retries, then DLQ | No (DLQ) | Manual replay from `hc.scoring.dlq` |
| MLflow or Triton unavailable during promotion | Promotion stalls or fails validation | Active routing stays on the last accepted version | Check promoter logs and retry reconciliation |
