# Delivery evidence and remaining acceptance work

Evidence reviewed 2026-11-29. The [business outcomes](../01-business/business-outcomes.md) and [epics](../02-product/epics.md) define the acceptance targets. This record tracks what the repository and dated runs substantiate.

## Deployment and evidence scope

The deployment interface is a target and environment pair. Shared service code and images serve both `eks-oss` and `aws-managed`. `ENV=test` selects Minikube and the AWS Emulator. `ENV=prod` selects real AWS. The lab Make entry point defaults to `TARGET=eks-oss` and `ENV=test`. Both AWS production targets are peers. [Target decision](../adr/0020-two-deployment-targets-one-trunk.md), [environment decision](../adr/0021-environments-dev-test-on-aws-emulator-prod-on-aws.md), [component matrix](../architecture/environments.md).

| Entry point | Scope |
|---|---|
| `make test-env-up TARGET=eks-oss ENV=test` | Lab setup, Terraform and target overlay. The lab runbook lists the Flink prerequisite for `make test-env-e2e`. |
| `make test-env-up TARGET=aws-managed ENV=test` | Lab target B setup with single-broker emulator MSK. RDS and ElastiCache are control-plane only. Workloads use in-cluster PostgreSQL and Redis. See target B's Kafka switch prerequisite. |
| `make k8s-target-<target> ENV=prod` | Applies the selected AWS overlay after reviewed provisioning, rendering, and secret setup. Use the target-specific procedure and capture release evidence against that target. |

Sources for entry points and prerequisites are the [lab runbook](test-env-runbook.md), [target A manifests](../../platform/targets/eks-oss/), and [target B instructions](../../platform/targets/aws-managed/README.md). Lab runs describe the cluster and configuration used on the run date. They provide functional and capacity observations in that environment. Real-AWS IAM, managed data planes, performance and failover require a real-AWS session.

## O1–O8 evidence audit

| Outcome | Evidence available | Acceptance evidence still needed |
|---|---|---|
| O1 Fast answer | Lab first-decision p95 at 150/s was 4.30 s in run f and 88.51 s in run g. Both 100/s steps were below 4 s p95. The measure ends at the first recorded decision. [Lab run](loadtest-2026-11-29-150.md) | Measure submission to visible status for both portal journeys and verify p95 ≤ 15 s under the release load profile. Capture the rate of applications with a visible status. |
| O2 Clear decision | Runs f and g each recorded one decision per application over 165,000 submissions. Recorder tests cover duplicate suppression, timeout and scoring DLQ fallback to manual review, and protection against late scores replacing a human decision. [Lab run](loadtest-2026-11-29-150.md), [recorder tests](../../tests/unit/decisions/test_recorder.py) | Reconcile all submitted IDs against visible statuses and stored model, score and reason metadata. Include fault and manual-review cases and specify the applicable metadata for decisions made without a score. |
| O3 Risk quality | The training pipeline evaluates AUC, estimates threshold costs, and records a feature-set digest. The registration path logs metrics to MLflow. [Training pipeline](../../services/model-lifecycle/training/model_pipeline.py), [registration](../../services/model-lifecycle/training/train_register.py) | Supply the candidate and active model evaluation on the same holdout, golden-record parity, and an approved expected-loss rationale for the active cutoff. Reconcile the outcome's no-regression target with the release checklist's 0.005 tolerance before sign-off. |
| O4 Fair lending | The governance handoff specifies excluding protected features and reviewing the approval-rate ratio. [E6 handoff](E6-fair-governed-model.md) | Inspect the serving model's actual feature manifest. Capture a per-version model card with group counts, approval-rate ratio, and risk-owner disposition if it falls below 0.80. |
| O5 Scale and survive | A lab ClickHouse pause recovered all 90 submissions in its test window. Both latest full lab runs reconciled all decisions, and one 150/s step had a five-minute latency stall. [Outage check](loadtest-2026-11-28-after-fixes.md), [latest lab run](loadtest-2026-11-29-150.md) | Run the 30/s, 10-minute profile and verify at least 99% decided in time. Drill scoring, a broker and the database primary with zero lost applications and zero outage-driven approvals. Record RPO ≤ 5 min and RTO ≤ 15 min for a restore. |
| O6 Safe change | Serving bundles carry digests and version metadata. The E7 handoff defines the training-data snapshot and reproduction checks. The release checklist is a blank template. [Bundle export](../../services/model-lifecycle/training/serving_export.py), [E7 handoff](E7-model-lineage.md), [release checklist](../release/checklist.md) | Trace the serving version to its code, exact training data and configuration. Rebuild and verify the data digest. Record promotion and rollback, UAT results, and a signed release decision for the candidate. |
| O7 Data protection | The repository contains staff and customer realm definitions, authorization tests and CI security scans. The lab E2E procedure checks KMS unwrap and masked citizen ID in the API response. [Realms](../../platform/foundation/identity/realms/), [authorization tests](../../tests/integration/api/test_access_control.py), [security gate](../security/ci-security-gate.md), [lab checks](test-env-runbook.md#e2e-checks) | Verify live signed-in access, staff MFA and deny cases for the candidate. Record security scan disposition and real-AWS allowed/denied service calls for IAM, KMS and S3. |
| O8 Explainable and accountable | Recorder tests cover saved reason codes and fallback audit events. Audit suites cover hash-chain logic and the PostgreSQL implementation. [Recorder tests](../../tests/unit/decisions/test_recorder.py), [audit unit tests](../../tests/unit/audit/test_audit.py), [PostgreSQL audit tests](../../tests/integration/audit/test_postgres_audit.py) | Verify readable reasons for every non-approval path and actor and rationale for every override. Time an auditor's reconstruction and verify the hash chain within the five-minute acceptance exercise. |

## ADR implementation and verification

Approval status follows each ADR. [ADR-0004](../adr/0004-kserve-and-bentoml-for-model-serving.md) is historical.

| Decision | Evidence and remaining acceptance work |
|---|---|
| [0001 ClickHouse warehouse](../adr/0001-use-clickhouse-as-data-warehouse.md) | Warehouse bootstrap and dbt marts are implemented. Verify row reconciliation and lookup performance for the selected deployment. |
| [0002 Kafka event backbone](../adr/0002-event-driven-architecture-with-kafka.md) | Shared topic contracts and Kafka producer/consumer paths exist. Verify replay, broker failover and application reconciliation under load. |
| [0003 Feast online features](../adr/0003-feast-as-feature-store.md) | Feast materializes features to Redis and coordinates readiness. Verify restart/rebalance and feature parity against the promoted bundle. |
| [0005 Kubernetes deployment](../adr/0005-migrate-to-kubernetes.md) | Service manifests and Make entry points exist. Verify a clean lab bootstrap and the selected AWS release candidate separately. |
| [0007 Flink stream processing](../adr/0007-flink-for-stream-processing.md) | The two Flink jobs and regression suites are present. Verify durable checkpoint restoration with the selected deployment configuration. |
| [0008 Load-test bottlenecks](../adr/0008-load-test-pipeline-bottleneck-fixes.md) | Latest lab runs show a stable 100/s step and variable tail latency at 150/s. Repeat the profile and diagnose the stall before claiming capacity. |
| [0009 Training and registration](../adr/0009-model-training-and-promotion-pipeline.md) | Training and registration remain applicable. ADR-0018 replaces the Bento serving path. Verify candidate-to-model lineage. |
| [0010 Knative scoring sequence](../adr/0010-knative-sequence-scoring-pipeline.md) | KafkaSource, Sequence and sinks are in the scoring manifests. Exercise retry exhaustion and successful decision recording on a running cluster. |
| [0011 Portals and shared contracts](../adr/0011-monorepo-layout-for-portals-contracts-and-environments.md) | Separate portal deployments and shared contracts exist. ADR-0015 and ADR-0017 amend the physical layout. Verify the signed candidate through both portal journeys. |
| [0012 Keycloak and portal BFFs](../adr/0012-keycloak-realms-and-bff-portals.md) | Realm definitions and BFF code exist. Verify MFA, session behavior and token audience in the deployed candidate. |
| [0013 Role-scoped data visibility](../adr/0013-role-based-data-and-explanation-visibility.md) | Authorization and access-control tests exist. Exercise forbidden access and explanation visibility for every intended role in UAT. |
| [0014 Personal data and opaque IDs](../adr/0014-applicant-personal-data-and-opaque-ids.md) | Identity and key wrapping have separate code paths. Verify KMS access, audit coverage and absence of direct identifiers in application events. |
| [0015 Service layout](../adr/0015-services-layout-high-cohesion-low-coupling.md) | Service code, feature contracts and shared libraries have established homes. Use import-linter to enforce dependencies in CI. |
| [0016 Training-data lineage (proposed)](../adr/0016-training-data-lineage-and-reproducible-models.md) | Bundles carry version metadata and digests. A reproducible, de-identified frozen extract, retention decision and reproduction drill remain open. |
| [0017 Platform foundation layout](../adr/0017-platform-foundation-layout.md) | Shared infrastructure and service-owned deploy manifests have separate homes. Remaining folder consolidation is deferred. |
| [0018 Triton serving](../adr/0018-serve-the-model-with-triton.md) | Promoter, explicit version routing and parity checks are implemented. Verify promotion and rollback on the release candidate. |
| [0019 CDC-only intake](../adr/0019-cdc-is-the-only-application-event-source.md) | The API persists intake and Debezium publishes changes. Verify one externally visible decision across replay and retry cases. |
| [0020 Two deployment targets (proposed)](../adr/0020-two-deployment-targets-one-trunk.md) | Both targets have overlays and Terraform roots. Cross-target wiring remains in place. Validate equivalent workloads on AWS before comparing them. |
| [0021 Lab and AWS modes (proposed)](../adr/0021-environments-dev-test-on-aws-emulator-prod-on-aws.md) | Lab and production modes are documented. Managed lab keeps PostgreSQL and Redis in-cluster. Real AWS verification remains open. |
| [0022 Key and certificate management (proposed)](../adr/0022-key-and-certificate-management.md) | KMS wrapping and cert-manager foundations exist. Verify rotation, trust and allowed/denied access on the selected target. |
| [0023 Model monitoring (proposed)](../adr/0023-model-monitoring-without-evidently.md) | PSI/CSI reporting and lab Prometheus rule wiring are implemented. Verify scheduled delivery and alert routing. Outcome-based monitoring requires loan performance data. |

## Reconciliation plan

1. Run the release candidate through both portal journeys and the lab API flow. Record the commit, image digests, model version, target, environment and run links with the O1, O2, O7 and O8 evidence.
2. Establish the serving model's parity, AUC baseline, threshold rationale, fairness report and data lineage. Have the risk owner review O3 and O4 and attach the evidence to the O6 release record.
3. Run the agreed load profile and failover and restore drills on the selected real-AWS target. Capture target-specific dependencies and access checks, application counts, latency and recovery times. Repeat on the other target for any comparative claims.
4. Close the [release checklist](../release/checklist.md) and record the [UAT sign-off](../release/uat-signoff-template.md) for the candidate. Keep test and production evidence labeled with its target, environment and run date.

## Lab follow-up, 2026-11-30

| Scope | Evidence | Remaining acceptance |
|---|---|---|
| Shared smoke | `TARGET=eks-oss` passed 29/29 API checks plus six pipeline checks. Synthetic application `HS-8E8591F1` generated one readiness event and one automated decision with no new enrichment DLQ message. The run recorded the deployed image IDs and Triton `credit_risk:1` in `~/crs-lab-run/smoke-RD8kBU/result.json` on the lab. | Run the same fixture on the new candidate and on the managed test deployment. The managed smoke preflight rejected the current in-cluster Kafka before creating an application. Switching Kafka on a shared cluster requires coordinating the cutover and rollback. |
| Model lineage | Direct and Kubeflow training paths capture the training frame digest and provenance. The test overlay requires lineage for newly routed champions. | Complete a live train–promote–reconstruct–rollback run. Verify the actual MLflow staging storage mapping before configuring deletion. |
| Review workflow | API and staff portal implement an exclusive, renewable review lease. The feature is enabled in the dev overlay. | Verify upgrade from existing records on PostgreSQL with concurrent underwriter sessions and run the browser decision journey on the release candidate. |
| Model monitoring | Alertmanager initially failed to start because the default webhook placeholder and root route matchers were invalid. After applying the lab override, Prometheus delivered a synthetic alert via Alertmanager to an in-cluster receiver. The current monitoring CronJob completed and Prometheus scraped its Pushgateway metrics. | Deploy the updated job image and provision the read-only PostgreSQL reader to exercise versioned override metrics. Observe the next scheduled invocation. Loan outcomes are required for delinquency and vintage analysis. |
| Tracing and audit | The earlier lab run correlated logs by application ID and verified the audit chain. | A continuous trace from intake to decision and the auditor's timed reconstruction exercise remain open. |

Prometheus provides the measurements for latency, backlog, error and model-monitoring objectives. Grafana shows how those signals change together and where to investigate. Kibana supplies per-application log evidence. Jaeger shows timing across connected spans. The audit trail records accountable business actions and their actors.

## ADR delivery follow-up, 2026-12-02

The lab BI recovery restored the reporting publisher and model monitoring from their CronJob templates. The publisher rebuilt and verified the legacy champion holdout. Monitoring wrote its report and ten score-bin rows. CSI reported insufficient feature coverage. Four Superset demo dashboards read isolated synthetic data from ops-db and ClickHouse. This supplies dashboard acceptance evidence for populated panels. Actual model decisions, repayment outcomes, sign-offs and source coverage require their own evidence. [Lab recovery](lab-bi-recovery.md), [BI demo](../../platform/analytics/superset/README.md#synthetic-cohort-dashboards).

| ADR and scope | Artifact or acceptance evidence still open |
|---|---|
| [0012 Identity and BFFs](../adr/0012-keycloak-realms-and-bff-portals.md), [0013 Role-scoped visibility](../adr/0013-role-based-data-and-explanation-visibility.md) | Staff MFA and access matrix for both portals and Superset. A lab OTP probe returned `acr=1` for Staff Portal and Superset. Need an accepted `acr=mfa` login, rejected password-only path, role checks and a real review with an audit record. |
| [0016 Training-data lineage](../adr/0016-training-data-lineage-and-reproducible-models.md), [0018 Triton](../adr/0018-serve-the-model-with-triton.md) | Per-version release evidence tying the served bundle to the ordered feature manifest, frozen data digest, holdout and evaluation. Attach parity, fairness, signed promotion and rehearsed rollback evidence. |
| [0020 Deployment targets](../adr/0020-two-deployment-targets-one-trunk.md), [0021 Lab and AWS modes](../adr/0021-environments-dev-test-on-aws-emulator-prod-on-aws.md) | Target-specific AWS acceptance and recovery records. Capture workload identity checks, deployed image digests, capacity, replay and recovery results under each candidate configuration. The lab smoke covers the emulator-backed test environment. |
| [0022 Keys and certificates](../adr/0022-key-and-certificate-management.md) | Rotation and restoration evidence for certificates, signing keys and managed secrets. Include certificate renewals, in-transit trust checks, storage encryption and KMS access on AWS, and a timed recovery exercise. |
| [0023 Model monitoring](../adr/0023-model-monitoring-without-evidently.md) | Scored-case coverage and decision-time feature evidence for CSI. Add input quality checks and verify scheduled report delivery, alert routing and owner acknowledgement. Build a loan booking and repayment mart before claiming realized delinquency, loss or model calibration. |

The NotebookLM monitoring framework shared in the project conversation informs three additions. Put feature coverage and pipeline quality alongside PSI/CSI in the Data Science view. Show denominators, owner and an investigation link for SRE alerts. For management, reconcile the application-to-booking funnel and label vintage horizons by maturity. Shadow swap-set volumes can be reported when both scores exist. Realized outcomes for the counterfactual policy require a comparison design and sufficient observed outcomes.

Post-reboot lab check: restarted the existing Minikube `mlops` profile and AWS Emulator container, then restored the Superset loopback forwards for ops-db and ClickHouse. The scoring Knative service, Loan API, decision recorder and Keycloak reported ready. Airflow's `status_history_bi` scheduled interval ending 09:35 UTC completed both source sync and validated mart publication.

## Lab evidence update

- [Drift and retraining](../architecture/drift-retraining-evidence.md) records both controlled scenarios and replay.
- The MinIO database restore took 26 seconds, followed by verification at 37 seconds from start. Checksums and counts matched, and the audit chain verified. Recovery point under continuous writes and the erasure scenario remain open.
- Fifty records across 53 bureau features matched between ClickHouse/dbt and the Flink UDF. Feast-to-scoring parity and a complete cross-service trace remain open.
- The synthetic decision cohort reconciled 44,651 decisions across operational and reporting stores. Shadow coverage was 2,929 pairs out of 17,619 eligible automated champion decisions (16.6%).
- Secure Kafka configuration passed render and unit checks. Staging traffic, TLS/SCRAM and ACL runtime behavior remain open.
