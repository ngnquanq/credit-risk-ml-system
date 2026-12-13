# Home Credit Credit Risk Platform

An automated loan decisioning platform built on the Home Credit Default Risk dataset. A loan application enters through an authenticated API, change data capture turns it into events, stream jobs and warehouse lookups build its features, the online feature store holds them, and an XGBoost model served by Triton scores the application. One automated decision is recorded per application; anything the system cannot decide goes to manual review. Applicants and staff use two Next.js portals with Keycloak sign-in. It is a portfolio-grade MLOps prototype measured on one lab machine, not a production SLA claim.

License: MIT ([LICENSE](LICENSE)).

## Architecture

```
Loan API -> PostgreSQL -> Debezium (CDC) -> Kafka -> Flink jobs and query consumers (bureau, DWH marts in ClickHouse)
  -> Feast materialiser -> Redis -> readiness coordinator (first 3/3 feature groups)
  -> hc.feature_ready -> scoring service -> Triton (FIL) -> hc.scoring -> decision recorder -> decision row / manual review
```

- CDC is the only source of application events. The API writes to PostgreSQL and object storage, not to Kafka ([ADR-0019](docs/adr/0019-cdc-is-the-only-application-event-source.md)).
- Readiness is edge-triggered: one `hc.feature_ready` per application when all three feature groups are present, or one `hc.feature_timeout` if they never are ([E3](docs/03-handoff/E3-exactly-once-readiness.md)).
- The decision recorder keeps one automated decision per application; failures go to dead-letter topics (`hc.enrichment.dlq`, `hc.decisions.dlq`) and readiness timeouts become `manual_review` with reason `features_incomplete` ([E5](docs/03-handoff/E5-decision-delivery.md), [DLQ runbook](docs/runbooks/dlq-redrive.md)).
- Models are data, not images. Triton holds the versions; a stateless promoter reads MLflow aliases and routes them ([ADR-0018](docs/adr/0018-serve-the-model-with-triton.md), [model serving](docs/architecture/model-serving.md)).
- Identity: Keycloak with two realms (`staff`, `customers`) and BFF portals ([ADR-0012](docs/adr/0012-keycloak-realms-and-bff-portals.md), [ADR-0013](docs/adr/0013-role-based-data-and-explanation-visibility.md), [ADR-0014](docs/adr/0014-applicant-personal-data-and-opaque-ids.md), [authn and authz](docs/architecture/authn-authz.md)).

Start with the [architecture reading path](docs/architecture/README.md) and the [container and component diagrams](docs/architecture/diagrams/README.md). The full [C4 model](docs/architecture/c4/README.md) also has: [overview](docs/architecture/c4/docs/01-overview.md), [containers](docs/architecture/c4/docs/02-context-and-containers.md), [runtime sequences](docs/architecture/c4/docs/04-runtime-sequences.md), [data flow](docs/architecture/c4/docs/05-data-flow.md), [deployment](docs/architecture/c4/docs/06-deployment.md). The documentation follows one chain: [business outcomes](docs/01-business/business-outcomes.md) -> [epics](docs/02-product/epics.md) -> [C4 and domain model](docs/architecture/domain-model.md) -> [handoff packages](docs/03-handoff/README.md). Start at [`docs/README.md`](docs/README.md).

## Architectural Trade-offs & Cost of Complexity

Every infrastructure boundary in this repository exists to solve a specific failure or governance mode in regulated consumer lending, and each carries an explicit operational trade-off:

| Choice | What it buys | What it costs & when NOT to use it |
|---|---|---|
| **CDC-only intake + async Kafka/Flink/Feast (`ADR-0019`, `E3`)** | Eliminates API dual-write drift; absorbs ClickHouse/bureau hiccups via offset rewind & DLQ; atomic Redis Lua scripts emit `hc.feature_ready` once across 3 async feature groups (`p95 = 3.86 s` at `100 req/s`). | Adds ~3 s end-to-end queuing/materialisation latency and stateful stream operations. **Do not use** for sub-100 ms card-present fraud authorisation (use synchronous pre-materialised online lookup + in-process inference instead). |
| **Triton FIL + stateless bundle promoter (`ADR-0018`)** | Models ship as hash-verified data bundles (`xgboost.ubj` + frozen `preprocess.json`), never new container images; native FIL computes exact TreeSHAP adverse-action reasons in milliseconds; instant alias rollback. | Requires object-store bundle coordination and GPU/CPU Triton capacity. **Overkill** for a single low-QPS batch/REST scorecard where an in-process FastAPI worker suffices. |
| **SR 11-7 governance, fail-safe policy & crypto-shredding (`ADR-0024`–`0027`)** | Thin/no-hit files (`< 2` bureau trades) and outages route to `manual_review` (never auto-approve); dual-key/three-key promotion (`fairness_review_required < 0.80` -> risk sign-off); GDPR/Decree-13 erasure shreds PII while preserving hash-chained E13 audit & decision records. | Higher manual-review volume on new-to-credit cohorts and stricter release ceremony than an ungoverned ML microservice. |

## Results

| Measure                | Value                                                                                                                     | Source                                                                |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------- |
| Model                  | XGBoost, 300 trees, depth 4, learning rate 0.05; AUC about 0.77 on the Kaggle training table                              | [`notebook/model_evaluation.ipynb`](notebook/model_evaluation.ipynb) |
| Data                   | 307,511 applications, 8.1% default rate                                                                                   | [`notebook/`](notebook/)                                             |
| Load test, baseline    | stable at 50 applications/s through the authenticated API; ClickHouse saturated first                                     | [2026-11-27](docs/03-handoff/loadtest-2026-11-27-full-flow.md)         |
| Load test, after fixes | stable at 100 applications/s over 10 min; first decision p50 3.17 s, p95 3.86 s; exactly one decision row per application | [2026-11-28](docs/03-handoff/loadtest-2026-11-28-after-fixes.md)       |
| Load test, capacity changes | 100/s stable in both runs. At 150/s, first-decision p95 varied from 4.30 s to 88.51 s across two runs. Both exploratory 200/s holds lasted three minutes. | [150/s capacity follow-up](docs/03-handoff/loadtest-2026-11-29-150.md) |
| Serving latency        | Triton GPU and CPU latency, throughput and submit-to-decision time                                                        | [model serving](docs/architecture/model-serving.md)                    |

All load numbers come from one shared lab host (single-node Minikube) and are capacity results, not an SLA.

## Repository layout

| Path              | Contents                                                                                                                                                                                                                                                     |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `services/`     | One folder per deployable: `loan-api`, `stream-features`, `feature-store`, `scoring`, `model-lifecycle`, `warehouse-orchestration` ([services/README.md](services/README.md))                                                                     |
| `contracts/`    | What services share: OpenAPI, topics, telemetry, `reason_map.json`, `feature_catalog/`                                                                                                                                                                   |
| `libs/`         | Shared libraries: `awsconfig`, `observability`, `preprocessing`, `transport_security`                                                                                                                                                                |
| `portals/`      | Next.js applicant and staff portals and their manifests                                                                                                                                                                                                      |
| `ml_data_mart/` | dbt project for the ClickHouse marts                                                                                                                                                                                                                         |
| `platform/`     | Kubernetes manifests by plane: `foundation` (certificates, external-secrets, identity, integration, observability), `storage`, `analytics`, `ml`, `config`, `environments`, `targets` ([ADR-0017](docs/adr/0017-platform-foundation-layout.md)) |
| `infra/`        | `terraform/{modules,targets/{eks-oss,aws-managed},probe}` and `emulator/` (the AWS Emulator image and probes)                                                                                                                                            |
| `scripts/`      | `local/` demo stack, `test-env/`, `ops/` (key rotation, PII rewrap, DLQ replay, password policy), `e2e/`, `bench/`, `chaos/`, `uat/`, `lab/`, `parity/`                                                                                    |
| `security/`     | `pip-audit-ignore.txt` for the CI security gate                                                                                                                                                                                                            |
| `tests/`        | `unit/`, `integration/`, `test_load/` (Locust)                                                                                                                                                                                                         |
| `notebook/`     | EDA and modelling notebooks; production code never imports from them                                                                                                                                                                                         |
| `docs/`         | Business, product, architecture, ADRs, handoff, security, runbooks, release, blog                                                                                                                                                                            |
| `make/`         | Area makefiles included by the `Makefile` (`make/*.mk`)                                                                                                                                                                                                  |

## How to run

### ML only

```bash
pip install -r requirements.txt
# Raw Kaggle CSVs go in data/ (https://www.kaggle.com/c/home-credit-default-risk)
jupyter notebook notebook/08_prepare_data.ipynb       # builds data/complete_feature_dataset.csv
python services/model-lifecycle/training/train_register.py \
    --data data/complete_feature_dataset.csv \
    --experiment credit-risk --register-name credit_risk_model
jupyter notebook notebook/model_evaluation.ipynb
```

Python 3.11 or newer (`requires-python` in `pyproject.toml`).

### Local stack without Kubernetes

Real sign-in, the real API and both portals on your machine, with demo data and pre-seeded decisions (no Kafka, Flink, Feast or model). Details, demo users and the E2E suite are in [`scripts/local/README.md`](scripts/local/README.md).

```bash
make local-ui-up                      # generates secrets, starts Keycloak, PostgreSQL, Redis, MinIO in Docker
make local-api                        # terminal 1
cd portals && pnpm dev:staff          # terminal 2
cd portals && pnpm dev:applicant      # terminal 3
make local-ui-down                    # stop and wipe
```

### Lab cluster (Minikube)

Use the [staged lab bootstrap](docs/03-handoff/test-env-runbook.md#cold-start-the-lab-base) on an empty Minikube profile. It starts the configured `mlops` profile and gives each stage a readiness check. `make k8s-core` establishes the Prometheus `ServiceMonitor` and `PodMonitor` CRDs before deploying the API and recorder. The Prometheus and Grafana workloads and ECK logging are optional. Supply deployment credentials through the environment.

Build the serving images before the first scoring deploy, including before `k8s-knative-complete`, which already applies scoring. Run the following against the running lab profile. Set `TRITON_DEVICE=cpu` for both serving targets on a CPU-only profile.

```bash
minikube -p mlops image load crs/tritonserver-fil:26.10
make build-triton build-promoter build-scoring
```

The Triton import assumes the already composed FIL-only r26.10 image is available locally. `build-triton` verifies it in Minikube. Follow the [serving stages](docs/03-handoff/test-env-runbook.md#serving-and-first-decision) and [first approved champion procedure](docs/architecture/model-serving.md#operator-runbook). Before sending test traffic, verify the routed Triton model version is ready, scoring has loaded that champion, and a new smoke application produces one recorded decision with that version. [Serving checks](docs/runbooks/scoring-down.md#verify-serving-and-the-recorded-outcome)

For the optional training prototype, run `make k8s-kubeflow-lab` after `make k8s-certificates`. The standalone lab install is API-only and omits the KFP UI, visualizations, viewer controller, cache server, and the multi-user and Istio integrations. Ray is optional (`make k8s-ray`). [Vendored dependencies](platform/VENDORED-DEPENDENCIES.md)

To deploy the portals, first bring up Keycloak with `make k8s-identity` and supply both portal client secrets in the environment. Build and load both exact `:dev` images from the repository root, then wait for both Deployments.

```bash
docker build -f portals/Dockerfile --build-arg APP=applicant-portal -t crs-applicant-portal:dev portals
docker build -f portals/Dockerfile --build-arg APP=staff-portal -t crs-staff-portal:dev portals
minikube -p mlops image load crs-applicant-portal:dev
minikube -p mlops image load crs-staff-portal:dev
make k8s-portals
kubectl -n portals rollout status deploy/applicant-portal --timeout=300s
kubectl -n portals rollout status deploy/staff-portal --timeout=300s
```

Use the [publish and digest checks](platform/environments/README.md#uat-image-publication) for UAT.

### Test environment (Minikube plus the AWS Emulator)

The test environment overlays the running Minikube lab and uses the AWS Emulator for Terraform and External Secrets. Start with the [base dependency inventory](docs/03-handoff/test-env-runbook.md#before-warm-start). Check [both Flink jobs and the recovery policy](docs/runbooks/flink-restore.md#verify-both-jobs) before running E2E.

```bash
make test-env-up TARGET=eks-oss ENV=test
make test-env-status TARGET=eks-oss ENV=test
# Verify both Flink jobs using the recovery runbook before continuing.
make test-env-e2e TARGET=eks-oss ENV=test
make test-env-down                   # stops the emulator; STOP_MINIKUBE=1 also stops Minikube
```

## Testing

```bash
make check     # ruff, import boundaries (lint-imports), unit and integration tests, contracts unchanged
OTEL_SDK_DISABLED=true python -m pytest tests/unit tests/integration -q
```

Integration tests use in-memory SQLite and need no infrastructure. Portal tests: `cd portals/packages/auth && pnpm test`; the 29-journey E2E suite is `cd portals && pnpm e2e:local` against the local stack. Load test: [`tests/test_load/`](tests/test_load/). The CI security gate is described in [`docs/security/ci-security-gate.md`](docs/security/ci-security-gate.md).

## Deployment targets and environments

Two AWS targets share one trunk of manifests and services. Identify a deployment by its target and environment, such as `eks-oss` with `ENV=test` or `aws-managed` with `ENV=prod`. Both targets are designed for an AWS production deployment; the target and environment ADRs ([0020](docs/adr/0020-two-deployment-targets-one-trunk.md), [0021](docs/adr/0021-environments-dev-test-on-aws-emulator-prod-on-aws.md)) are still Proposed, and [ADR-0031](docs/adr/0031-one-aws-target-state-by-well-architected-pillars.md) is the Proposed target state. [Target decision](docs/adr/0020-two-deployment-targets-one-trunk.md), [delivery evidence audit](docs/03-handoff/delivery-reconciliation.md).

| Target              | Terraform                                                                     | Kustomize                                                       | What runs where                                                                                     |
| ------------------- | ----------------------------------------------------------------------------- | --------------------------------------------------------------- | --------------------------------------------------------------------------------------------------- |
| `eks-oss` (A)     | [`infra/terraform/targets/eks-oss`](infra/terraform/targets/eks-oss)         | [`platform/targets/eks-oss`](platform/targets/eks-oss)         | EKS runs the open-source components (PostgreSQL, Kafka, Redis, ClickHouse, Keycloak, Triton, Flink) |
| `aws-managed` (B) | [`infra/terraform/targets/aws-managed`](infra/terraform/targets/aws-managed) | [`platform/targets/aws-managed`](platform/targets/aws-managed) | RDS, MSK and ElastiCache; ClickHouse, Keycloak and Triton on EKS                                    |

Where each target stands, kept apart because "written" and "proven" are different claims:

| Target | Configuration in the repository | Release approval | Evidence on the lab (AWS Emulator) | Verified on real AWS |
| --- | --- | --- | --- | --- |
| `eks-oss` | Terraform, Kustomize and render scripts for `test` and `prod` | None recorded: the credit policy is unsigned and the UAT overlay still has placeholder digests | [E2E run 2026-11-30](docs/03-handoff/eks-oss-emulator-e2e-2026-11-30.md) | No. Nothing applies to real AWS automatically |
| `aws-managed` | Terraform, Kustomize and render scripts for `test` and `prod` | None recorded, same reasons | [Emulator compatibility](docs/03-handoff/aws-emulator-compatibility.md): some managed services are simulated, not proven | No |

Shared Terraform modules are in [`infra/terraform/modules`](infra/terraform/modules). Make targets: `target-eks-oss-render`, `target-eks-oss-put-secrets`, `k8s-target-eks-oss`, `k8s-target-eks-oss-eso`, `target-aws-managed-plan`, `target-aws-managed-apply`, `target-aws-managed-render`, `target-aws-managed-put-secrets`, `k8s-target-aws-managed`.

Production has two extra stages that are deliberately not part of `k8s-target-<target> ENV=prod`, because each needs something that exists only once the target is applied: `make k8s-keda-prod TARGET=<eks-oss|aws-managed> ENV=prod` (ScaledObjects with broker authentication; needs `make k8s-keda` and the Kafka client Secrets) and, for eks-oss only, `make k8s-ops-db-ha-prod ENV=prod` (CloudNativePG with S3 backups through the pod IRSA role; needs the rendered `irsa` component and `make k8s-cnpg-operator`). Each stops with a message when a prerequisite is missing.

For production, supply `AWS_PROD_ACCOUNT_ID`, `TF_PROD_STATE_BUCKET`, and the intended AWS credentials. Set `TF_PROD_STATE_REGION` if the versioned state bucket is in a different region. Copy the target's `prod.tfvars.example` to `prod.tfvars` and set the production values. Run `bash scripts/prod-terraform.sh <target> plan` and use `apply` through the release checklist. Each target uses its own encrypted S3 state key with lockfiles enabled. Existing production state must already be in that key before using the wrapper.

Run `make target-<target>-put-secrets ENV=prod APPLY=1` with the required values exported or with explicit `PROD_ENV_FILES`. The command checks the state backend and the AWS caller account. Omit `APPLY=1` to validate the required inputs without writing. Overlay application waits for ExternalSecrets before restarting dependent services.

Environments ([ADR-0021](docs/adr/0021-environments-dev-test-on-aws-emulator-prod-on-aws.md), [matrix](docs/architecture/environments.md)): dev and test are the same environment, one lab machine with Minikube and the AWS Emulator. Prod is real AWS, created on demand; nothing in this repository applies to real AWS automatically. The emulator cannot show IAM and key-policy enforcement, multi-broker MSK, RDS logical replication or performance; the matrix lists the checks done statically instead. Emulator compatibility: [aws-emulator-compatibility.md](docs/03-handoff/aws-emulator-compatibility.md), image and probes: [`infra/emulator/`](infra/emulator/README.md).

## Security

- Internal CA through cert-manager (`make k8s-certificates`, `make k8s-transport-ca`); TLS settings in `libs/transport_security`.
- Password policy per NIST SP 800-63B-4 (`scripts/ops/apply_password_policy.sh`), MFA in the staff realm.
- Keys: inventory, rotation and compromise handling in [key management](docs/security/key-management.md) and the [key compromise runbook](docs/security/key-compromise-runbook.md); Keycloak signing-key rotation (`scripts/ops/rotate_signing_key.py`) and PII key rewrap (`scripts/ops/rewrap_pii.py`); [ADR-0022](docs/adr/0022-key-and-certificate-management.md).
- PII is encrypted with wrapped keys and addressed by opaque ids ([ADR-0014](docs/adr/0014-applicant-personal-data-and-opaque-ids.md)); audit events are hash-chained.
- Control mapping: [NIST mapping](docs/security/nist-control-mapping.md), [threat model](docs/security/threat-model.md), [configuration and secrets](docs/security/configuration-and-secrets.md).
- CI gate for secrets, code, dependencies, manifests, images and the running API: [ci-security-gate.md](docs/security/ci-security-gate.md).

## Documentation index

| Where                                                   | What                                                                                                                                                                                                                 |
| ------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [`docs/README.md`](docs/README.md)                     | Reading order: why, what, how, build next                                                                                                                                                                            |
| [`docs/adr/`](docs/adr/README.md)                      | Architecture decision records (0001 to 0031)                                                                                                                                                                         |
| [`docs/architecture/`](docs/architecture/README.md) | Reading path, [C2 and C3 diagrams](docs/architecture/diagrams/README.md), [C4 model](docs/architecture/c4/README.md), [domain model](docs/architecture/domain-model.md), [model serving](docs/architecture/model-serving.md), [environments](docs/architecture/environments.md), [authn and authz](docs/architecture/authn-authz.md) |
| [`docs/03-handoff/`](docs/03-handoff/README.md)        | Handoff packages per epic, load-test reports, emulator compatibility, test-env runbook                                                                                                                               |
| [`docs/security/`](docs/security/threat-model.md)      | Threat model, key management, NIST mapping, CI gate                                                                                                                                                                  |
| [`docs/runbooks/`](docs/runbooks/README.md)            | [Operations checklist](docs/runbooks/operations-checklist.md), failover, DLQ redrive, broker loss, Keycloak and scoring outages                                                                                                                                                     |
| [`docs/release/`](docs/release/checklist.md)           | Release checklist and UAT sign-off template                                                                                                                                                                          |
| [`docs/blog/`](docs/blog/README.md)                    | Blog outline: two ways to run a credit risk platform on AWS                                                                                                                                                          |

## Troubleshooting

- `make k8s-core` times out waiting for `kafka-broker-0` on the first run (large image pull). Wait for `kubectl rollout status statefulset/kafka-broker -n data-services`, then re-run; the target is idempotent.
- Feast pods crash with `EndpointConnectionError`: they need `serving-minio.model-serving.svc.cluster.local`. Run `make k8s-model-serving`; the pods recover on their own.
- Elasticsearch or Prometheus stay Pending on a small machine: skip `make k8s-logging` and `make k8s-monitoring`; the core platform works without them.
- API pods in `ImagePullBackOff`: the images are built into the Minikube Docker daemon, not pulled. Run `make build-api build-consumers` first.
- After the Minikube IP changes (restart): `minikube -p mlops stop && make k8s-up`. To start over: `minikube delete -p mlops`, then `make k8s-up`.
- No decisions after a lab reboot: Flink job graphs disappear with the JobManager. Run `make test-env-flink-recover TARGET=<eks-oss|aws-managed>` (see [Flink recovery](docs/03-handoff/test-env-runbook.md#flink-recovery)).

## Dataset and credit

[Home Credit Default Risk](https://www.kaggle.com/c/home-credit-default-risk) (Kaggle): external bureau data and internal loan history. The data is not in the repository; place the CSV files in `data/`. Async inference pattern reference: [Building async ML inference pipelines with Knative Eventing and KServe](https://medium.com/cars24-data-science-blog/building-asynchronous-ml-inference-pipelines-with-knative-eventing-and-kserve-79a7ab80bc79).
