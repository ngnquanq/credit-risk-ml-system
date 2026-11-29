# 1. Overview

This is the C4 description of the current Credit Risk Decisioning Platform runtime and its deployment targets. It is grounded in the service code, Kubernetes manifests, Makefile targets and Terraform/Kustomize configuration. The lab runs Minikube with an AWS Emulator; `eks-oss` and `aws-managed` describe production configurations and are not claims that production is deployed or verified.

The model lives in [`workspace.dsl`](../workspace.dsl). Every diagram here is generated from it, so change the DSL rather than the pictures.

The Streamlit form is retired. Current web entry points are the [applicant and staff portals](../../../../portals/README.md).

## What the system does

1. An applicant or staff member authenticates through Keycloak and submits an application through a Next.js portal. The FastAPI service stores it in PostgreSQL.
2. Debezium turns the committed row into the Kafka CDC event; the API does not publish a second scoring event.
3. Three branches run in parallel and each produce one feature group:
   - **Applicant features.** A PyFlink job derives them from the application itself.
   - **Bureau features.** A Python service fetches the applicant's bureau history from ClickHouse, and a second PyFlink job aggregates it into about 60 `BUREAU_*` features.
   - **Internal-history features.** A Python service looks up the applicant's previous-loan, POS and credit-card aggregates in the dbt marts.
4. The Feast materialiser writes all groups to Redis. A Redis Lua coordinator publishes `hc.feature_ready` once all groups arrive, and publishes `hc.feature_timeout` at the hard deadline when a group is missing.
5. Knative Eventing delivers ready events through a Sequence to the Triton-backed scoring service. A KafkaSink writes results to `hc.scoring`; the decision recorder persists decisions and routes scoring failures or timeouts to manual review.
6. Models are trained (locally or with Kubeflow and Ray) and registered in MLflow. The promoter verifies the champion bundle and Triton parity before updating champion/challenger routing. A failed check leaves the active route unchanged.

## Scope

| In scope | Out of scope / superseded |
|---|---|
| Services under `services/`, `platform/`, `ml_data_mart/`, the `Makefile` deployment targets, and Terraform under `infra/terraform/targets/` | Historical Docker Compose stacks and unimplemented business capabilities such as OCR. |
| Current lab runtime, data flows, production-target configuration and model lifecycle | Live production runtime verification (not available in this repository view) |

## How to read the views

| Level | View key | Question it answers |
|---|---|---|
| L0 | `L0-Landscape` | What exists around the platform? |
| L1 | `L1-Context` | Who uses it, and which external systems does it depend on? |
| L2 | `L2-All` | The main containers and how they connect, at a glance. The per-plane views open each part up |
| L2 | `L2-1-Intake` | Applicant/staff portals, API, operational database, documents and CDC hand-off |
| L2 | `L2-2-Feature-Pipeline` | One CDC topic → three feature topics → online store → readiness event |
| L2 | `L2-3-Scoring` | Readiness, timeout and failure paths through Knative/Triton to recorded decisions or manual review |
| L2 | `L2-4-Warehouse` | CSVs → ClickHouse → dbt marts → training snapshot |
| L2 | `L2-5-Model-Lifecycle` | Train → register → validate → promote and update serving routes |
| L2 | `L2-6-Ops` | Observability and the load-test harness |
| L2 | `L2-7-Kafka-Topology` | Every producer and consumer of every topic |
| L3 | `L3-API`, `L3-Flink`, `L3-Bureau-Service`, `L3-DWH-Service`, `L3-Feast-Materialiser`, `L3-Scoring-Service`, `L3-Training-Pipeline`, `L3-dbt` | The internals of each custom-code container |
| Dynamic | `D1` … `D8` | Numbered runtime flows (see [Runtime sequences](04-runtime-sequences.md) for full sequence diagrams) |
| Deployment | `Deploy-Lab`, `Deploy-EKS-OSS`, `Deploy-AWS-Managed` | Lab topology and two AWS target configurations, with verification status |

## Notation

| Shape / colour | Meaning |
|---|---|
| Person | A human role |
| Blue box | Container we run (custom code or configured product) |
| Light blue box | Component inside a custom-code container |
| Orange pipe | Kafka topic (modelled as a container so producers and consumers are explicit) |
| Green cylinder / folder | Database / object store |
| Purple hexagon | Knative Eventing resource |
| Grey robot | Controller that reconciles Kubernetes resources |
| Grey box | Batch Job or infrastructure product |
| **Red outline** (`Risk`) | Works, but has a defect or fragility recorded in [Findings](07-findings.md) |
| **Dashed red** (`Gap`) | Missing: the design implies it, but nothing implements it |
| Dashed / faded (`Optional`, `Unused`) | Deployed or wired but not active on the default path |

Relationships point in the direction of **dependency** (who initiates). A consumer points *to* the topic it reads from, and the arrow label says "Consumes". To follow data instead of dependencies, use the [Data flow](05-data-flow.md) section.

## Key numbers

| Item | Value | Source |
|---|---|---|
| Training data | 307,511 applications, 8.1% default | Kaggle Home Credit Default Risk |
| Model | XGBoost, 300 trees, depth 4, lr 0.05, 24 features (19 numeric, 5 categorical), threshold 0.3 | `services/model-lifecycle/training/train_register.py` |
| Test AUC | ~0.77 | README |
| Kafka | 1 broker, 8 platform topics × 4 partitions, RF 1 | `platform/data/k8s/message-broker/04-kafka-init.yaml` |
| Latest load test | 29.4 insert RPS for 3 min; only 17.5% of events reached `hc.scoring` in the window; bottleneck is KafkaChannel → KServe delivery | `tests/test_load/RESULTS.md` |
| Cluster | Minikube, 20 CPU, 24 GB RAM, 80 GB disk, 15 namespaces | `Makefile` (`k8s-up`) |
| Tests | 179 passed, 1 skipped (unit + integration), after removing tests for deleted dead code | local run, 2026-11-21 |

## Architecture decisions

Decisions are recorded as ADRs in [`docs/adr/`](../../../adr/): ClickHouse (0001), Kafka event-driven (0002), Feast (0003), KServe + BentoML (0004), Kubernetes (0005), Flink (0007), load-test fixes (0008), training and promotion pipeline (0009), Knative Sequence (0010). ADR-0006 (Clean Architecture) is referenced from `docs/architecture/system-overview.md` but the file does not exist.
