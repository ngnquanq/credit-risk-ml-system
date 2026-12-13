# 1. Overview

This is the C4 description of the current Credit Risk Decisioning Platform runtime and its deployment targets. It is grounded in the service code, Kubernetes manifests, Makefile targets and Terraform/Kustomize configuration. The lab runs Minikube with an AWS Emulator; `eks-oss` and `aws-managed` describe production configurations and are not claims that production is deployed or verified.

The model lives in [`workspace.dsl`](../workspace.dsl). Every diagram here is generated from it, so change the DSL rather than the pictures.

For reading, the hand-laid [container and component diagrams](../../diagrams/README.md) are clearer: one question per picture, one-way labelled arrows, and a `file:line` evidence record for each relationship. They add the drift chain, the monitoring inputs and outputs and the Pushgateway, which the DSL does not model yet. The [operations checklist](../../../runbooks/operations-checklist.md) turns this material into a study and upkeep plan.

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
| Load test | Superseded: the 2026-11-21 run (29.4 insert RPS, KServe-era bottleneck) predates the Triton path. Current figures: [150/s run](../../../03-handoff/loadtest-2026-11-29-150.md) | `docs/03-handoff/loadtest-2026-11-29-150.md` |
| Cluster | Minikube, 20 CPU, 24 GB RAM, 80 GB disk, 15 namespaces | `Makefile` (`k8s-up`) |
| Tests | 179 passed, 1 skipped (unit + integration), after removing tests for deleted dead code | local run, 2026-11-21 |

## Architecture decisions

Decisions are recorded as ADRs in [`docs/adr/`](../../../adr/): ClickHouse (0001), Kafka event-driven (0002), Feast (0003), KServe + BentoML (0004), Kubernetes (0005), Flink (0007), load-test fixes (0008), training and promotion pipeline (0009), Knative Sequence (0010). ADR-0006 (Clean Architecture) is referenced from `docs/architecture/system-overview.md` but the file does not exist.

## Generated view inventory

These full-size exports are available for detailed inspection. Use the focused architecture pages for the reading path.

- [D1-Submit-Application](images/D1-Submit-Application.svg)
- [D2-Feature-Engineering](images/D2-Feature-Engineering.svg)
- [D3-Score-Application](images/D3-Score-Application.svg)
- [D4-Upload-Document](images/D4-Upload-Document.svg)
- [D5-Warehouse-Bootstrap](images/D5-Warehouse-Bootstrap.svg)
- [D6-Train-and-Register](images/D6-Train-and-Register.svg)
- [D7-Promote-to-Serving](images/D7-Promote-to-Serving.svg)
- [Deploy-AWS-Managed](images/Deploy-AWS-Managed.svg)
- [Deploy-EKS-OSS](images/Deploy-EKS-OSS.svg)
- [Deploy-Lab](images/Deploy-Lab.svg)
- [Deploy-Minikube-All](images/Deploy-Minikube-All.svg)
- [Deploy-Minikube-RealTime](images/Deploy-Minikube-RealTime.svg)
- [L0-Landscape](images/L0-Landscape.svg)
- [L1-Context](images/L1-Context.svg)
- [L2-1-Intake](images/L2-1-Intake.svg)
- [L2-2-Feature-Pipeline](images/L2-2-Feature-Pipeline.svg)
- [L2-3-Scoring](images/L2-3-Scoring.svg)
- [L2-4-Warehouse](images/L2-4-Warehouse.svg)
- [L2-5-Model-Lifecycle](images/L2-5-Model-Lifecycle.svg)
- [L2-6-Ops](images/L2-6-Ops.svg)
- [L2-7-Kafka-Topology](images/L2-7-Kafka-Topology.svg)
- [L2-All](images/L2-All.svg)
- [L3-API](images/L3-API.svg)
- [L3-Bureau-Service](images/L3-Bureau-Service.svg)
- [L3-DWH-Service](images/L3-DWH-Service.svg)
- [L3-Feast-Materialiser](images/L3-Feast-Materialiser.svg)
- [L3-Flink](images/L3-Flink.svg)
- [L3-Scoring-Service](images/L3-Scoring-Service.svg)
- [L3-Training-Pipeline](images/L3-Training-Pipeline.svg)
- [L3-dbt](images/L3-dbt.svg)
- [T-D11-Staff-Submit](images/T-D11-Staff-Submit.svg)
- [T-D12-Applicant-Self-Service](images/T-D12-Applicant-Self-Service.svg)
- [T-D13-Review-and-Audit](images/T-D13-Review-and-Audit.svg)
- [T-D15-Scoring-Outage](images/T-D15-Scoring-Outage.svg)
- [T-Deploy-Target](images/T-Deploy-Target.svg)
- [T-E11-API-Authz](images/T-E11-API-Authz.svg)
- [T-E11-Identity-Access](images/T-E11-Identity-Access.svg)
- [T-E12-Portals](images/T-E12-Portals.svg)
- [T-E13-Audit-Trail](images/T-E13-Audit-Trail.svg)
- [T-E14-Explainability](images/T-E14-Explainability.svg)
- [T-E15-Failover](images/T-E15-Failover.svg)
- [T-E2-Feature-Catalog](images/T-E2-Feature-Catalog.svg)
- [T-E3-Readiness](images/T-E3-Readiness.svg)
- [T-E5-Decision-Delivery](images/T-E5-Decision-Delivery.svg)
- [T-E5-Decision-Flow](images/T-E5-Decision-Flow.svg)
- [T-E5-Scoring-Policy](images/T-E5-Scoring-Policy.svg)
- [T-E6-Governed-Model](images/T-E6-Governed-Model.svg)
- [T-E9-API-Security](images/T-E9-API-Security.svg)
- [T-L1-Context](images/T-L1-Context.svg)
