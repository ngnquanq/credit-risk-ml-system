# System Architecture

> **Superseded by the C4 model in [`c4/`](c4/README.md)**, which is verified against the code. This page is kept as a short summary.

## Data Flow

```
Loan App → PostgreSQL → Debezium (CDC) → Kafka hc.applications.public.loan_applications
  ├─ Flink CDC job ─────────────────────────────→ hc.application_features
  ├─ bureau service (ClickHouse) → hc.application_ext_raw → Flink bureau job → hc.application_ext
  └─ DWH service (ClickHouse marts) ────────────→ hc.application_dwh
       → Feast materialiser → Redis → hc.feature_ready
       → Knative KafkaSource → Sequence → scoring service (Knative Service) → Triton (FIL)
       → KafkaSink → hc.scoring → decision recorder → decision row / manual review
```

The API writes only to PostgreSQL and object storage; Debezium is the only source of application events ([ADR-0019](../adr/0019-cdc-is-the-only-application-event-source.md)).

## Architecture Diagram

```mermaid
graph TB
    subgraph Data["Data Platform"]
        PG[PostgreSQL] --> DEB[Debezium]
        DEB --> KFK[Kafka]
        KFK --> FL[Flink]
        FL --> KFK
        KFK --> CH[ClickHouse lookups and marts]
    end

    subgraph ML["ML Platform"]
        MLF[MLflow] --> PRO[Promoter]
        PRO --> MIO[MinIO]
        MIO --> TRI[Triton]
        KFK -->|Knative Eventing| SCR[Scoring service]
        SCR --> TRI
        KFK --> FST[Feast materialiser]
        FST --> RD[Redis]
        RD --> SCR
    end

    subgraph OBS["Observability"]
        PROM[Prometheus] --> GRAF[Grafana]
        ECK[ECK Stack]
    end
```

## Components

| Component | Technology | ADR |
|-----------|-----------|-----|
| Operational DB | PostgreSQL | — |
| CDC | Debezium | [ADR-0002](../adr/0002-event-driven-architecture-with-kafka.md) |
| Event Streaming | Kafka | [ADR-0002](../adr/0002-event-driven-architecture-with-kafka.md) |
| Stream Processing | Flink | [ADR-0007](../adr/0007-flink-for-stream-processing.md) |
| Data Warehouse | ClickHouse | [ADR-0001](../adr/0001-use-clickhouse-as-data-warehouse.md) |
| Feature Store | Feast | [ADR-0003](../adr/0003-feast-as-feature-store.md) |
| Model Serving | Triton (FIL) behind a Knative scoring service, model versions as data in MinIO | [ADR-0018](../adr/0018-serve-the-model-with-triton.md) (supersedes [ADR-0004](../adr/0004-kserve-and-bentoml-for-model-serving.md)), [ADR-0010](../adr/0010-knative-sequence-scoring-pipeline.md) |
| Model Registry | MLflow | — |
| Training | Kubeflow + Ray | — |
| Observability | Prometheus + Grafana + ECK | — |
| Identity | Keycloak (realms `staff`, `customers`), Next.js BFF portals | [ADR-0012](../adr/0012-keycloak-realms-and-bff-portals.md) |
| Infrastructure | Kubernetes | [ADR-0005](../adr/0005-migrate-to-kubernetes.md) |
| App Architecture | Clean Architecture | ADR-0006 (never written; see [history](../history/clean-architecture-migration-guide.md)) |
