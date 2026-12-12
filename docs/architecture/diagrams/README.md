# Container and component diagrams (C2 and C3)

These are the diagrams to read first when you want to know how the running system fits together. Each one shows one question and stays small enough to read at full size. Every arrow is backed by a file and line in the repository (see [How these were produced](#how-these-were-produced)).

The [Structurizr model](../c4/README.md) remains the full C4 model and the source of the generated views in `c4/docs/images/`. This folder holds the hand-laid views; the two are compared in [Differences from the Structurizr model](#differences-from-the-structurizr-model).

## How to read them

| Rule | Meaning |
|---|---|
| One arrow, one direction | No double-headed arrows. A request and its response are one arrow from the caller to the one called. |
| Label = verb + preposition + `[protocol]` | For example `reads online features from [Redis]`. No arrow is labelled "uses". |
| Solid or dashed | Solid is synchronous. Dashed is asynchronous or periodic (Kafka, schedules). |
| Kafka topics are containers | Each topic is its own blue rounded box, so every producer and consumer is explicit. There is no central "bus" box. |
| Two notations, stated per view | Request-driven views point from the caller to the one called. Message-driven views point in the direction messages flow (producer, topic, consumer). The subtitle of each view says which one applies. |
| Orange and blue | Orange arrows are calls. Blue arrows are data and events. Purple is the model lifecycle, grey is observability. |
| Dashed boxes | Boundaries: Kubernetes cluster, namespace, container, object storage. |

Each view has a table of what every element does in [`tables/`](tables/), generated with the picture.

## C2: containers

Current runtime (lab and the `eks-oss` target). The AWS target adds edge services in front of the ingress and managed stores behind it; those are described in [AWS target state](../aws-target-state.md).

### Intake and identity

![C2 intake and identity](svg/c2-intake.svg)

A browser reaches ingress-nginx, which routes the applicant host, staff host, API paths and the auth host. The two Next.js portals are backend-for-frontend services: they run the OIDC code flow, keep sessions in Redis and call the Loan API as the signed-in user. The API verifies tokens against Keycloak's signing keys, writes through PgBouncer to Operations PostgreSQL, and signs presigned upload policies so that the browser uploads documents straight to the `loan-documents` bucket. In the AWS targets the API also wraps PII data keys with KMS; the base configuration wraps them locally.

[Element table](tables/c2-intake.md)

### Feature pipeline

![C2 feature pipeline](svg/c2-features.svg)

Debezium turns each committed application row into a change event. Three consumers each produce one feature group: a Flink job (applicant features), the bureau consumer plus a second Flink job (bureau aggregates), and the DWH consumer (warehouse history). The Feast materialiser consumes all three feature topics, writes Redis, and announces `hc.feature_ready` when all three groups have arrived or `hc.feature_timeout` when a group is late. Failures of the bureau and DWH consumers go to `hc.enrichment.dlq`.

[Element table](tables/c2-features.md)

### Scoring

![C2 scoring](svg/c2-scoring.svg)

Knative delivers `hc.feature_ready` and `hc.feature_timeout` to the scoring service. Scoring reads the champion and challenger versions from the routing ConfigMap, features from Feast Redis and the registry bucket, serving bundles from `model-bundles`, and calls Triton over gRPC. It publishes a decision event to `hc.scoring`, or a failed delivery to `hc.scoring.dlq`. The decision recorder consumes those topics and `hc.feature_timeout` and writes one status row per event. A timeout or a scoring failure ends in manual review, never in an automatic approval. See the [scoring-down runbook](../../runbooks/scoring-down.md).

[Element table](tables/c2-scoring.md)

### Warehouse and BI

![C2 warehouse and BI](svg/c2-warehouse.svg)

Airflow loads staged tables and publishes marts to ClickHouse, reads status-history source data from the operations database, and reads and writes training snapshots in the `credit-risk-snapshots` bucket. dbt builds the Gold models in ClickHouse. Superset reads marts and monitoring datasets from ClickHouse and reporting datasets from PostgreSQL.

[Element table](tables/c2-warehouse.md)

### Model lifecycle

![C2 model lifecycle](svg/c2-lifecycle.svg)

A drift alert travels Prometheus, Alertmanager, drift-receiver and then a REST call that starts the Airflow DAG `evaluate_credit_retraining`. The DAG has no schedule and needs two fresh monitoring reports; a successful run only registers a candidate. Training runs as a Kubeflow pipeline run (fetch snapshot, tune with Ray, train and register in MLflow). The promoter is the only writer of the routing ConfigMap: it reads approved versions from MLflow, publishes model files and bundles to S3, loads Triton and writes routing. The daily model-monitoring job reads decision events from `hc.scoring`, versioned bins and routing, writes reports to S3 and aggregates to ClickHouse, and pushes metrics through the Pushgateway. See the [score PSI breach runbook](../../runbooks/score-psi-breach.md).

[Element table](tables/c2-lifecycle.md)

## C3: components

Component views exist only for containers with custom code. Components come from the Structurizr model; the main ones were spot-checked against the source (scoring policy, engine and Triton client, readiness coordinator, audit writer, the three training pipeline steps).

### Loan API

![C3 Loan API submit path](svg/c3-api-submit.svg)

The submit path follows Clean Architecture: routes call a workflow, the workflow works on domain entities and a repository port, and the PostgreSQL repository implements the port. The document adapter issues presigned upload policies. [Element table](tables/c3-api-submit.md)

![C3 Loan API security](svg/c3-api-security.svg)

Every request passes the API key guard, token verification and the authorization policy. The review routes add claims and audit; the audit writer inserts hash-chained events when the audit database is configured. [Element table](tables/c3-api-security.md)

### Streaming and enrichment

![C3 Flink jobs](svg/c3-flink.svg)

Two Flink jobs run in one cluster. Each consumes one topic, calls a PyFlink UDF per record and upserts to its sink topic. [Element table](tables/c3-flink.md)

![C3 bureau service](svg/c3-bureau.svg)

A batch consume loop reads change events, extracts the applicant id, fetches bureau rows from ClickHouse and publishes the raw payload. [Element table](tables/c3-bureau.md)

![C3 DWH service](svg/c3-dwh.svg)

The same loop pattern for warehouse history: up to 20 concurrent lookups build a flat record that is published to `hc.application_dwh`. [Element table](tables/c3-dwh.md)

![C3 Feast materialiser](svg/c3-feast.svg)

Consumer threads feed micro-batch buffers; the writer updates the online store and reports arrivals to the readiness coordinator. The coordinator counts groups in Redis (Lua script), publishes `hc.feature_ready` once per application and publishes `hc.feature_timeout` when the hard deadline passes with a group missing. [Element table](tables/c3-feast.md)

### Scoring and recording

![C3 scoring service](svg/c3-scoring.svg)

The scoring endpoint orchestrates six steps: load the model, fetch features, map them to model columns, predict through Triton, apply the decision policy with reason codes, and wrap the result as a CloudEvent. [Element table](tables/c3-scoring.md)

![C3 decision recorder](svg/c3-decision-recorder.svg)

The recorder reads decision events, scoring failures and feature timeouts, maps each to an automated decision or a manual-review referral, and writes one idempotent status row. The Kafka offset is committed only after the row is saved. Malformed events go to `hc.decisions.dlq`. [Element table](tables/c3-decision-recorder.md)

### Model lifecycle and operations

![C3 model promoter](svg/c3-model-promoter.svg)

The reconciler resolves the desired model from the registry, checks version readiness and parity on Triton, and only then lets the routing writer activate the new routing. [Element table](tables/c3-model-promoter.md)

![C3 training pipeline and workflows](svg/c3-training-and-workflows.svg)

The retraining gate submits a candidate to the Kubeflow pipeline. Source sync, the mart publisher and dbt build the reporting marts in ClickHouse. [Element table](tables/c3-training-and-workflows.md)

![C3 portals](svg/c3-portals.svg)

Both portals separate sign-in, sessions and pages. Sessions live in Redis; pages call the Loan API. [Element table](tables/c3-portals.md)

## How these were produced

1. A read-only scan of the repository by region (intake and identity, data and features, scoring and lifecycle, platform and operations) listed containers, components and relationships. Each relationship cites a file and line.
2. All 349 cited references were checked mechanically (the file exists and the line is inside it), and a sample of 16 relationships was read against the source. Results are in [`evidence/scan-merged.json`](evidence/scan-merged.json). A relationship with no direct evidence is marked `inferred` there and is drawn only where the source supports it.
3. Component structure (C3) comes from the Structurizr model. Only the components listed in the C3 section above were spot-checked against source files; the rest follow the model.
4. The views are laid out by hand in [`src/`](src/), because automatic layout produced crossing arrows and unreadable labels.

### Known gaps

- Producers and consumers of `hc.scoring.dlq` and `hc.decisions.dlq` are not established beyond the decision recorder; `hc.application_pii` is reserved and has no writer.
- The producer of `hc.application_dwh` is inferred from the topic contract and the DWH consumer's code.
- The External Secrets mappings are not drawn: the mapping manifests were outside the scanned files.
- The push from the model-monitoring job to the Pushgateway is inferred from the deployed gateway and the Prometheus scrape target; the job's own code was not traced for it.
- Some arrow labels are close together on the model-lifecycle view.

## Differences from the Structurizr model

The Structurizr model does not yet contain the Pushgateway, the Alertmanager and drift-receiver hop, or the Kafka exporter, so its model-lifecycle views show the retraining trigger more directly than the system implements it. Superset is drawn here with both of its datasources (PostgreSQL and ClickHouse). Update `workspace.dsl` when you want those elements in the generated views; CI checks that the SVGs match the DSL but does not compare the DSL with these views.

## One file with every diagram

[`all-diagrams.drawio`](all-diagrams.drawio) is a single draw.io file with 44 pages: the 16 C2 and C3 views, then the 28 extras below. Open it in draw.io and switch pages at the bottom. It is built from the separate files by `python3 docs/architecture/diagrams/src/build.py --bundle`; edit the separate files, then rebuild the bundle.

## Other diagrams from the review artifact

[`drawio/extra/`](drawio/extra/) holds the remaining views of the review artifact as editable draw.io files (28 files, logos reduced to 96 px). They are hand-edited sources: nothing generates them, and they have no exported SVG here.

| Files | What |
|---|---|
| `l1-context`, `dynamic`, `dictionary`, `keys`, `security`, `observability`, `training`, `cicd` | L1 context, dynamic flows, notation dictionary and the security, key, observability, training and CI/CD views |
| `deploy`, `deploy-lab`, `deploy-eks-oss`, `deploy-aws-managed`, `devstack`, `devstack4` | Deployment views and the classic dev stack |
| `aws-*`, `overview-aws`, `target-aws` | AWS target-state views (ADR-0031, Proposed). The `aws-c4-*` slices and `aws-lifecycle` still draw the earlier drift trigger and monitoring inputs; use the [model lifecycle view](#model-lifecycle) for those. |

## Regenerate

```bash
python3 docs/architecture/diagrams/src/build.py            # writes drawio/ and tables/
python3 docs/architecture/diagrams/src/build.py --export   # also writes svg/ (needs the draw.io desktop CLI)
python3 docs/architecture/diagrams/src/build.py --bundle   # writes all-diagrams.drawio from drawio/ and drawio/extra/
```

| Path | What it is |
|---|---|
| `src/lib.py` | Slice builder: nodes, topics, boundaries, one-way edges with waypoints |
| `src/c2.py`, `src/c3.py` | The views |
| `logos/` | Product logos, 96 px, used only to identify the product |
| `evidence/scan-merged.json` | Containers, components and relationships with `file:line` evidence |
| `drawio/`, `svg/`, `tables/` | Generated. Edit the sources in `src/`, not these |
