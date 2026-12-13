# Architecture Decision Records

Records of significant architectural decisions. Each ADR captures **why** a decision was made, what alternatives were evaluated, and the trade-offs.

## Where an ADR sits

An ADR is not a step in the chain from outcome to story. It is the record of a decision taken while an epic is being shaped.

```mermaid
flowchart LR
    O["Outcome<br/>why"] --> E["Epic<br/>what"]
    E --> F["Features and stories<br/>how we know it works"]
    E -. "needs a significant choice" .-> A["ADR<br/>why we built it this way"]
    A -. "constrains" .-> F
    A -. "creates follow-up work" .-> E
```

- It **serves** outcomes and epics: every ADR names them in its "Serves" section, and an epic lists its ADRs.
- It is written for an *architecturally significant* decision: one that affects a quality attribute (security, scalability, reliability, modifiability) or the structure of the system, and is costly to change. Class design and library versions are not.
- It is short (one or two pages) and **not edited once accepted**. A changed decision is a new ADR that supersedes the old one, and each names the other.
- It does not hold tasks. Work that follows from its consequences goes to the epic (as a feature, or as an enabler if it only prepares the ground).
- Its "Compliance" section names the test or check that would fail if the decision stopped being followed.

Sections follow Richards and Ford (*Fundamentals of Software Architecture*, the chapter on architecture decisions, from Michael Nygard's 2011 format). "Serves" and the security additions (threats in the context, residual risk in the consequences) are this repository's own, drawn from the same books' guidance on tracing decisions and on security architecture.

## Index

| ADR | Title | Status |
|-----|-------|--------|
| [0001](0001-use-clickhouse-as-data-warehouse.md) | ClickHouse as Data Warehouse | Accepted |
| [0002](0002-event-driven-architecture-with-kafka.md) | Event-Driven Architecture with Kafka | Accepted |
| [0003](0003-feast-as-feature-store.md) | Feast as Feature Store | Accepted |
| [0004](0004-kserve-and-bentoml-for-model-serving.md) | KServe + BentoML for Model Serving | Superseded by 0018 |
| [0005](0005-migrate-to-kubernetes.md) | Migrate to Kubernetes | Accepted |
| 0006 | Clean Architecture (never written; see [history](../history/clean-architecture-migration-guide.md)) | Accepted |
| [0007](0007-flink-for-stream-processing.md) | Flink for Stream Processing | Accepted |
| [0008](0008-load-test-pipeline-bottleneck-fixes.md) | Load Test Pipeline Bottleneck Fixes | Accepted |
| [0009](0009-model-training-and-promotion-pipeline.md) | Automated Model Training and Promotion Pipeline | Partly superseded by 0018 |
| [0010](0010-knative-sequence-scoring-pipeline.md) | Knative Sequence for Scoring Pipeline Reply Routing | Accepted |
| [0011](0011-monorepo-layout-for-portals-contracts-and-environments.md) | Monorepo layout for portals, contracts and environments | Accepted |
| [0012](0012-keycloak-realms-and-bff-portals.md) | Keycloak with two realms, and backend-for-frontend portals | Accepted |
| [0013](0013-role-based-data-and-explanation-visibility.md) | Role-based visibility of customer data and explanations; officers do not decide | Accepted |
| [0014](0014-applicant-personal-data-and-opaque-ids.md) | Applicant personal data is kept apart and encrypted; URLs carry opaque ids only | Accepted |
| [0015](0015-services-layout-high-cohesion-low-coupling.md) | One folder per deployable service; services share only contracts | Accepted |
| [0016](0016-training-data-lineage-and-reproducible-models.md) | Every model run records where its data came from; the data is kept only for models that serve | Proposed |
| [0017](0017-platform-foundation-layout.md) | `platform/foundation` holds what everything else runs on; service deployment config sits with the service | Accepted |
| [0018](0018-serve-the-model-with-triton.md) | Serve the model with Triton; the model is data, not an image | Accepted |
| [0019](0019-cdc-is-the-only-application-event-source.md) | CDC is the only application event source | Accepted |
| [0020](0020-two-deployment-targets-one-trunk.md) | Two deployment targets (`eks-oss`, `aws-managed`) on one trunk, same images, adapters with contract tests | Proposed |
| [0021](0021-environments-dev-test-on-aws-emulator-prod-on-aws.md) | Dev and test on the AWS Emulator, prod on real AWS on demand | Proposed |
| [0022](0022-key-and-certificate-management.md) | Key and certificate management: internal CA, cryptoperiods, NIST-aligned password policy | Proposed |
| [0023](0023-model-monitoring-without-evidently.md) | Model monitoring stays domain logic in model-lifecycle; no Evidently; the platform gives Prometheus, Grafana and Alertmanager | Proposed |
| [0024](0024-bureau-segment-and-input-coverage-rules.md) | Bureau segment and input coverage rules: thin and no-hit files go to review, no thin-file model yet, a lab-only bureau simulator | Proposed |
| [0025](0025-controlled-human-overrides.md) | Senior-underwriter overrides, audit evidence and low-side floor | Proposed |
| [0026](0026-dual-key-promotion.md) | Dual-key promotion to champion: owner and independent validation, neither the author | Accepted |
| [0027](0027-applicant-erasure-by-crypto-shredding.md) | Right to erasure by crypto-shredding the applicant identity; decisions and audit stay | Accepted |
| [0029](0029-scale-kafka-consumers-on-lag.md) | Scale the Kafka consumers on consumer-group lag with KEDA; the API keeps its CPU HPA | Accepted |
| [0030](0030-aws-services-added-only-where-the-emulator-shows-behaviour.md) | Add AWS services only where the emulator shows their behaviour: SNS, Object Lock, CloudWatch, CloudTrail, WAF/ALB, Athena | Proposed |
| [0031](0031-one-aws-target-state-by-well-architected-pillars.md) | One AWS target state shaped by the six Well-Architected pillars; open-source parts stay on EKS | Proposed |

## By epic (pilot)

The identity and access flow is the first slice written this way. The other epics list their decisions as they are revisited.

| Epic | Decisions |
|---|---|
| [E11 Identity and access](../02-product/epics.md#e11-identity-and-access) | [0012](0012-keycloak-realms-and-bff-portals.md) Keycloak, two realms, portals as backends-for-frontend · [0013](0013-role-based-data-and-explanation-visibility.md) who sees which data · [0014](0014-applicant-personal-data-and-opaque-ids.md) personal data and opaque ids |
| [E7 Model promotion](../02-product/epics.md#e7-automated-traceable-model-promotion) | [0009](0009-model-training-and-promotion-pipeline.md) the promotion pipeline · [0016](0016-training-data-lineage-and-reproducible-models.md) data lineage and frozen data for serving models (Proposed) · [0018](0018-serve-the-model-with-triton.md) Triton serving, shadow scoring, promotion by alias |

## Creating a New ADR

1. Copy [template.md](template.md) → `XXXX-short-title.md`
2. Fill in all sections, including **Serves** (outcomes, epics) and **Compliance** (the check that proves it is followed)
3. Add the entry to the index above and to the epic's "Decisions" row
