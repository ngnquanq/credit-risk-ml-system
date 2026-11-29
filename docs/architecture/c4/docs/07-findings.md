# 7. Findings

This register records the current disposition of the original C4 findings. The
C4 `Risk` and `Gap` tags include historical design annotations. Use the
evidence and remaining work below when reviewing current behavior.

| ID | Status | Current evidence and remaining work |
|---|---|---|
| F-01 | Implemented | Flink returns negative days for employed applicants and the Kaggle sentinel for missing employment start. [Transform tests](../../../../tests/unit/flink/test_application_transforms.py). |
| F-02 | Implemented | The Flink UDF follows the dbt mart for null aggregates and duplicate bureau rows. A ClickHouse-generated fixture checks all 52 aggregate outputs for its cases. The Kafka Consumers CI job runs the Flink unit suite. [Parity test](../../../../tests/unit/flink/test_bureau_transform.py) and [feature parity handoff](../../../03-handoff/E2-feature-catalog-and-parity.md). |
| F-03, F-05 | Implemented | CDC is the sole application intake event source. Feast owns readiness publication. [CDC decision](../../../adr/0019-cdc-is-the-only-application-event-source.md) and [readiness handoff](../../../03-handoff/E3-exactly-once-readiness.md). |
| F-04 | Implemented | The recorder persists decisions, and the API exposes application status. The load test observed one decision per application. [Decision delivery](../../../03-handoff/E5-decision-delivery.md) and [lab evidence](../../../03-handoff/loadtest-2026-11-29-150.md). |
| F-06 | Partial | Bureau, warehouse and Feast consumers use manual commits. Feast commits the processed offsets after an online write and readiness coordination succeed. Lab crash recovery, rebalance behavior and poison-message handling still need release evidence. |
| F-07, F-08 | Design superseded | The current training pipeline selects inputs through an explicit feature set and excludes the entity key. Verify artifact lineage and fairness against the exact promoted bundle. [Governed model handoff](../../../03-handoff/E6-fair-governed-model.md) and [training lineage ADR](../../../adr/0016-training-data-lineage-and-reproducible-models.md). |
| F-09 | Partial | Fresh tables use explicit sort keys. The lab migration handles existing tables, and the latest test verified ordering and row counts for all six dbt marts. [Sort-key migration](../../../../scripts/lab/clickhouse_sort_keys.sh) and [lab verification](../../../03-handoff/loadtest-2026-11-28-after-fixes.md). |
| F-10 | Implemented | The scoring feature fetcher caches its Feast store. [Feature fetcher](../../../../services/scoring/features.py). |
| F-11 | Partial | The latest load profile repeated stable results at 100/s. A 150/s run still saw a transient multi-stage stall. [Capacity follow-up](../../../03-handoff/loadtest-2026-11-29-150.md). |
| F-12, F-16 | Design superseded | The Triton promoter reconciles MLflow aliases to serving bundles and routing. Validate promotion and recovery with the current implementation. [Triton ADR](../../../adr/0018-serve-the-model-with-triton.md) and [lineage handoff](../../../03-handoff/E7-model-lineage.md). |
| F-13 | Open | The lab Flink jobs have no durable checkpoints. The EKS OSS overlay configures S3 checkpoints and savepoints. Validate the restore procedure for both jobs and quantify duplicate effects across a restart. [Flink operations](../../../../services/stream-features/flink/README.md). |
| F-14 | Environment gap | The single-node lab exercises recovery paths. High availability requires a multi-node deployment and failover evidence. [Deployment targets](../../../adr/0020-two-deployment-targets-one-trunk.md) and [resilience handoff](../../../03-handoff/E15-resilience-failover.md). |
| F-15 | Implemented | The Feast sweeper emits a hard timeout and the recorder routes it to manual review. [Readiness handoff](../../../03-handoff/E3-exactly-once-readiness.md). |
| F-17 | Partial | Identity, authorization and audit have dedicated implementations. The Security Gate and environment-specific security checks still require release evidence. [Identity handoff](../../../03-handoff/E11-identity-access.md) and [release verification](../../../03-handoff/README.md#lab-and-release-verification). |
| F-18 | Partial | The lab deploy targets wire Filebeat to Elastic, OTLP spans from the API, enrichment consumers, scoring service and recorder to Jaeger, and scoring and drift metrics to Prometheus. Verify live delivery and cross-hop trace continuity. Some hops still require correlation by structured application identifiers. [Telemetry contracts](../../../../contracts/telemetry). |
