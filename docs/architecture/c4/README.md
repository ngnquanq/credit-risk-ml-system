# C4 architecture model

The architecture of the Credit Risk Decisioning Platform in [Structurizr DSL](https://docs.structurizr.com/dsl). The current runtime is modeled once: applicant and staff portals with Keycloak, CDC-driven feature processing, Feast readiness and hard timeouts, Knative/Triton scoring, decision recording and model promotion. The lab and both AWS targets have separate deployment views. Production views describe configuration and are not evidence of a production deployment.

> **Two sets of diagrams.** This folder is the Structurizr model: one model, every view generated and checked in CI. For reading, start with the hand-laid [container and component diagrams](../diagrams/README.md) (one question per picture, evidence per arrow). They show the drift chain (Prometheus, Alertmanager, drift-receiver, Airflow), the model-monitoring inputs and outputs, and the Pushgateway, none of which `workspace.dsl` models yet. Update the DSL when you want them in the generated views.

For the code-backed reading order, six domain summaries, deployment caveats and visual acceptance criteria, see the [C4 reader path and visual criteria](reader-path-and-visual-criteria.md). Start with that guide before reviewing the detailed diagrams.

| Path | What it is |
|---|---|
| [`workspace.dsl`](workspace.dsl) | **Source of truth.** C4 model, runtime relationships, deployment environments, views and styles. |
| [`docs/`](docs/) | Narrative sections, embedded in Structurizr via `!docs` and readable on GitHub (Mermaid renders natively). |
| [`docs/images/`](docs/images/) | SVGs of every view, generated from the DSL. Do not edit by hand. |

## Read in this order

1. [Overview](docs/01-overview.md): scope, view index, notation, key numbers
2. [Context and containers](docs/02-context-and-containers.md): L1 and L2, with a catalogue of every container
3. [Components](docs/03-components.md): L3 for the custom-code containers
4. [Runtime sequences](docs/04-runtime-sequences.md): 9 Mermaid sequence diagrams with payloads, retries and failure branches, plus a failure-mode table
5. [Data flow](docs/05-data-flow.md): DFDs, topic catalogue, message shapes, store catalogue, training-vs-serving feature lineage
6. [Deployment](docs/06-deployment.md): namespaces, workloads, deploy order, ports, resources, scaling limits
7. [Findings](docs/07-findings.md): 20 places where the build departs from the design, each tagged on the diagrams

## Views

| Level | Keys |
|---|---|
| Landscape / context | `L0-Landscape`, `L1-Context` |
| Containers | `L2-All`, `L2-1-Intake`, `L2-2-Feature-Pipeline`, `L2-3-Scoring`, `L2-4-Warehouse`, `L2-5-Model-Lifecycle`, `L2-6-Ops`, `L2-7-Kafka-Topology` |
| Components | `L3-API`, `L3-Flink`, `L3-Bureau-Service`, `L3-DWH-Service`, `L3-Feast-Materialiser`, `L3-Scoring-Service`, `L3-Training-Pipeline`, `L3-dbt` |
| Dynamic | `D1-Submit-Application`, `D2-Feature-Engineering`, `D3-Score-Application`, `D4-Upload-Document`, `D5-Warehouse-Bootstrap`, `D6-Train-and-Register`, `D7-Promote-to-Serving` |
| Deployment | `Deploy-Lab`, `Deploy-EKS-OSS`, `Deploy-AWS-Managed`; historical Minikube views remain available |

## Formats used, and why

| Concern | Format | Reason |
|---|---|---|
| Structure (C4 L1–L3, deployment) | Structurizr DSL | One model, many consistent views. Elements are defined once. |
| Runtime "which elements take part" | Structurizr dynamic views | Stay in sync with the model, because they fail validation if a relationship does not exist |
| Runtime detail (payloads, alt/loop/par, failures) | Mermaid `sequenceDiagram` | Dynamic views cannot express alternatives or loops. Mermaid renders on GitHub. |
| Data flow | Mermaid `flowchart` DFDs + tables | C4 arrows show dependency, not data direction |

## Reading the diagrams

Start with the platform overview, then open the focused views for feature readiness, scoring, model lifecycle and deployment. The generated Structurizr views use a compact layout, an embedded legend and technology icons where the labels leave room. Dynamic views use step numbers. Static views show dependencies.

The editable draw.io views and their SVG previews live in [presentation/](presentation/). Keep their labels aligned with the model when a service, event or deployment boundary changes.

The visual references are the [FSDS project overview](https://github.com/cvinhnguyen/card-fraud-platform/blob/main/docs/images/platform-overview.svg), [system flows](https://github.com/cvinhnguyen/card-fraud-platform/blob/main/docs/images/platform-system-layers-1-2.svg), [agent layer](https://github.com/cvinhnguyen/card-fraud-platform/blob/main/docs/images/platform-system-layer-3.svg), [deployment](https://github.com/cvinhnguyen/card-fraud-platform/blob/main/docs/images/platform-deployment.svg), and [CI/CD](https://github.com/cvinhnguyen/card-fraud-platform/blob/main/docs/images/platform-cicd.svg).

## C2 and C3 walkthroughs

| Area | Views | Source walkthrough |
| --- | --- | --- |
| Intake and identity | `L2-1-Intake`, `L3-Applicant-Portal`, `L3-Staff-Portal`, `L3-API` | [Intake, identity and review](../components/intake.md) |
| Streaming and readiness | `L2-2-Feature-Pipeline`, `L2-7-Feature-Topics`, `L3-Flink`, `L3-Bureau-Service`, `L3-DWH-Service`, `L3-Feast-Materialiser` | [CDC and readiness](../components/streaming.md) |
| Scoring and decision recording | `L2-3-Scoring`, `L2-7-Decision-Topics`, `L3-Scoring-Service`, `L3-Decision-Recorder` | [Scoring and decision recording](../components/scoring.md) |
| Model lifecycle and monitoring | `L2-5-Model-Lifecycle`, `L2-6-Ops`, `L3-Training-Pipeline`, `L3-Model-Promoter` | [Training, promotion and drift](../components/model-lifecycle.md) |
| Warehouse and BI | `L2-4-Warehouse`, `L2-8-Reporting`, `L3-Airflow`, `L3-dbt` | [Warehouse, reporting and business impact](../components/reporting.md) |
| Platform, deployment and operations | `L2-6-Ops`, deployment views | [Platform and operations](../components/platform-operations.md) |

The overview and complete Kafka topology are reference views. The focused Kafka readiness and scoring illustrations in [presentation/](presentation/) cover the runtime paths in `L2-2-Feature-Pipeline` and `L2-3-Scoring`. Numbered arrows describe runtime order. C2/C3 dependency arrows identify callers and dependencies.

## View, validate, export

Run from the repository root. Structurizr and PlantUML images are pinned by digest in the export script.

```bash
# Regenerate exported diagrams after editing workspace.dsl
python scripts/c4_export.py --write

# Validate the DSL and fail if any checked-in SVG is stale (also run in CI)
python scripts/c4_export.py --check

# Browse interactively (http://localhost:8081, workspace 1)
docker run -it --rm -p 8081:8080 -v "$PWD/docs/architecture/c4:/usr/local/structurizr" structurizr/structurizr@sha256:8aebde645a7cc8d3b9e1e774cd6d75a84ce45d74ae70eb783876182fe7db31a2 local
```

Other export formats from the same command: `-f mermaid` (C4 views as Mermaid flowcharts), `-f plantuml/c4plantuml`, `-f websequencediagrams` (dynamic views), `-f json`.

## Conventions

- **Identifiers** are hierarchical (`crs.api.routes`). Kafka topics are containers tagged `Topic`, so every producer and consumer is an explicit relationship.
- **Relationship direction is dependency** (who initiates). Consumers point at the topic they read. Data direction is in [Data flow](docs/05-data-flow.md).
- **Tags carry meaning.** `Risk` (red outline) works but is fragile or wrong. `Gap` (dashed red) is missing. `Optional`/`Unused` is deployed but inactive. Each `Risk`/`Gap` maps to an ID in [Findings](docs/07-findings.md).
- **Element `properties`** hold `source` (code path) and `k8s` (workload). They are visible in the Structurizr UI.
- **ADRs** stay in [`docs/adr/`](../../adr/) and are linked rather than imported with `!adrs`, because the Docker mount only sees this directory. Copying them would create a second copy to keep in sync.

## Keeping it true

When you change code that adds or removes a container, topic, consumer group, Kafka key or deployment knob, update `workspace.dsl` in the same commit, re-run validate, and regenerate the SVGs. When you fix a finding, remove its `Risk`/`Gap` tag and mark it in `docs/07-findings.md`.
