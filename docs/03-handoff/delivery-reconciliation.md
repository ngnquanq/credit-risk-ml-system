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
| O1 Fast answer | Lab first-decision p95 at 150/s was 4.30 s in run f and 88.51 s in run g. Both 100/s steps were below 4 s p95. The measure ends at the first recorded decision. [Lab run](loadtest-2026-11-29-150.md) | Run the [portal-visible acceptance check](#o1-portal-visible-release-acceptance) under the release load profile. |
| O2 Clear decision | Runs f and g each recorded one decision per application over 165,000 submissions. Recorder tests cover duplicate suppression, timeout and scoring DLQ fallback to manual review, and protection against late scores replacing a human decision. [Lab run](loadtest-2026-11-29-150.md), [recorder tests](../../tests/unit/decisions/test_recorder.py) | Reconcile all submitted IDs against visible statuses and stored model, score and reason metadata. Include fault and manual-review cases and specify the applicable metadata for decisions made without a score. |
| O3 Risk quality | The training pipeline evaluates AUC, estimates threshold costs, and records a feature-set digest. The registration path logs metrics to MLflow. [Training pipeline](../../services/model-lifecycle/training/model_pipeline.py), [registration](../../services/model-lifecycle/training/train_register.py) | Supply the candidate and active model evaluation on the same holdout, golden-record parity, and an approved expected-loss rationale for the active cutoff. Reconcile the outcome's no-regression target with the allowed AUC regression, which the risk owner has not yet chosen (see the release checklist), before sign-off. |
| O4 Fair lending | The governance handoff specifies excluding protected features and reviewing the approval-rate ratio. [E6 handoff](E6-fair-governed-model.md) | Inspect the serving model's actual feature manifest. Capture a per-version model card with group counts, approval-rate ratio, and risk-owner disposition if it falls below 0.80. |
| O5 Scale and survive | A lab ClickHouse pause recovered all 90 submissions in its test window. Both latest full lab runs reconciled all decisions, and one 150/s step had a five-minute latency stall. [Outage check](loadtest-2026-11-28-after-fixes.md), [latest lab run](loadtest-2026-11-29-150.md) | Run the 30/s, 10-minute profile and verify at least 99% decided in time. Drill scoring, a broker and the database primary with zero lost applications and zero outage-driven approvals. Record RPO ≤ 5 min and RTO ≤ 15 min for a restore. |
| O6 Safe change | Serving bundles carry digests and version metadata. The E7 handoff defines the training-data snapshot and reproduction checks. The release checklist is a blank template. [Bundle export](../../services/model-lifecycle/training/serving_export.py), [E7 handoff](E7-model-lineage.md), [release checklist](../release/checklist.md) | Trace the serving version to its code, exact training data and configuration. Rebuild and verify the data digest. Record promotion and rollback, UAT results, and a signed release decision for the candidate. |
| O7 Data protection | The repository contains staff and customer realm definitions, authorization tests and CI security scans. The lab E2E procedure checks KMS unwrap and masked citizen ID in the API response. [Realms](../../platform/foundation/identity/realms/), [authorization tests](../../tests/integration/api/test_access_control.py), [security gate](../security/ci-security-gate.md), [lab checks](test-env-runbook.md#e2e-checks) | Verify live signed-in access, staff MFA and deny cases for the candidate. Record security scan disposition and real-AWS allowed/denied service calls for IAM, KMS and S3. |
| O8 Explainable and accountable | Recorder tests cover saved reason codes and fallback audit events. Audit suites cover hash-chain logic and the PostgreSQL implementation. [Recorder tests](../../tests/unit/decisions/test_recorder.py), [audit unit tests](../../tests/unit/audit/test_audit.py), [PostgreSQL audit tests](../../tests/integration/audit/test_postgres_audit.py) | Verify readable reasons for every non-approval path and actor and rationale for every override. Time an auditor's reconstruction and verify the hash chain within the five-minute acceptance exercise. |

## Outcome traceability

Each row links an outcome to its epic, the automated checks that exist in the repository and the evidence that must still be collected from a real run. A test path is not acceptance evidence for a deployment; the last column is. The owner is the role that signs the row in the [release checklist](../release/checklist.md).

| Outcome | Epic | Automated checks | Manual or run evidence still needed | Owner |
|---|---|---|---|---|
| O1 Fast answer | E1, E3, E4, E12 | `tests/unit/scoring`, `tests/unit/decisions/test_submit_to_decision_metric.py` | Portal-visible release acceptance (see the O1 portal-visible release acceptance section) | Platform |
| O2 Clear decision | E5 | `tests/unit/decisions`, `tests/integration/api` | One decision per application on the candidate, DLQ drained | Platform |
| O3 Risk quality | E2, E6, E10 | `tests/unit/training`, `tests/unit/scoring/test_decision_policy.py`, `tests/unit/scoring/test_policy_file.py` | Signed credit policy and holdout evidence for the promoted version | Risk owner |
| O4 Fair lending | E6 | `tests/unit/model_lifecycle/promoter` | Feature manifest inspection and approval-rate ratio review | Risk owner |
| O5 Scale and survive | E8, E15 | `tests/unit/consumers`, `tests/unit/flink`, `tests/unit/infra` | Chaos and restore drills on the candidate target | Platform |
| O6 Safe change | E7, E16 | `tests/unit/model_lifecycle`, `tests/unit/infra` | Release checklist filled with digests and rollback rehearsal | Release manager |
| O7 Data protection | E9, E11 | `tests/unit/identity`, `tests/unit/authz`, `tests/integration/identity` | KMS unwrap and masked identifier check on the candidate, security scans green | Security |
| O8 Accountable | E13, E14 | `tests/unit/audit`, `tests/integration/audit`, `tests/unit/decisions/test_applicant_reasons.py` | Audit chain verification on the candidate | Compliance |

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

## O1 portal-visible release acceptance

Run authenticated applicant self-service and staff-assisted submission journeys against the release candidate under the agreed release load profile. Time each journey in the browser from the final submit action to the first displayed decision for that application's public ID. A qualifying status is approved, rejected or referred to manual review. A submission confirmation, a pending status and a status visible only through the API do not qualify.

For each journey, use all unique accepted applications in the measured cohort as the denominator. Count an idempotent retry once, and record rejected or failed submissions separately. The numerator is the number of those accepted applications with a qualifying status visible within 15 seconds. Include late, missing and browser-error outcomes after acceptance in the denominator and keep them out of the numerator. O1 passes when both journeys reach at least 95%, each with a nonempty cohort.

Record the commit, image digests, model version, target, environment, load profile, run interval and per-journey accepted, on-time, late and missing counts in the release evidence. Report observed browser latencies alongside those counts. Use [database deadline reconciliation](../runbooks/decision-latency-burn.md#accepted-submission-reconciliation) to distinguish decision delivery delays from portal delays.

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

## Release candidate e76cded on Minikube

- GitHub Actions passed all eight test jobs and the Security Gate for the candidate.
- The `mlops` lab's ops-db backup Job `ops-db-backup-release-20261204180348` completed before migration 021. A PostgreSQL catalog query confirmed that `application_idempotency` exists after the migration.
- AWS CLI verified the emulator account `000000000000` using the lab CA and explicit endpoint. Synthetic S3 put/get, KMS encrypt/decrypt, and Secrets Manager create/read checks passed. The temporary object, bucket and secret were cleaned up. The Kafka control-plane list call passed. This does not establish MSK data-plane operation.
- The schema-only Feast check resolved 23 of 23 features for `v2-no-gender` and rejected the legacy gender input. Live bundle parity and the cross-service trace require release smoke evidence.
- The synthetic vintage fixture covers expected booking counts and observed-loan delinquency denominators. The fixture runs locally and does not establish scheduled ops-db to ClickHouse publication or realized portfolio impact.
- The first candidate Loan API image omitted the `erasure` package and failed at import. The Dockerfile now copies the package. Running the application import inside the rebuilt `rc-20261204T1804Z-e76cded-api2` image succeeded.
- Loan API, both enrichment consumers and the decision recorder completed their rolling updates on `mlops`. Knative revision `scoring-00011` took 100% of scoring traffic. Its diagnostic endpoint reported champion bundle 1 loaded and challenger version 2. After the initial smoke preflight reported zero Flink jobs, both jobs were submitted again from latest offsets using the lab runbook.
- The MinIO-forwarded smoke passed all six checks, including 31/31 API checks, one automated decision and one readiness event for the submitted application, zero new enrichment DLQ messages, masked PII and a ready Triton model. The API checks included the original response on identical idempotent replay and HTTP 409 on a changed payload. The lab evidence is under `~/crs-release-evidence/rc-20261204T1804Z-e76cded/`.
- The 30 applications/s, 600-second Minikube load run accepted all 18,000 submissions. All 18,000 had exactly one recorded automated decision within 15 seconds of send, with zero missing database rows. First recorded decision latency from HTTP response was p50 2.97 s, p95 4.02 s, max 7.62 s. This measurement ends at the database decision and does not cover browser status latency.
- Prometheus captured submit traffic. The Kibana data view received no matching logs during the observed window. Elasticsearch crossed its 95% disk flood watermark and Filebeat reported bulk write failures. The sampled application trace query returned HTTP 404 from Jaeger, so cross-service tracing remains open.

## Lab follow-up, 2026-12-05

- AGY recorded an applicant trace with five services, a staff MFA login with `acr=mfa`, and an auditor reconstruction in 28.39 seconds. Elasticsearch returned 97 hits for the selected application and the audit-chain check returned 1. The lab evidence files are `observability-correlation.json`, `mfa-review-audit.json` and `audit-verify.log` under the release evidence directory.
- The scoring pod drill recovered in 13.65 seconds. All 12 submitted applications reached manual review, with zero lost or approved without a score. The Kafka drill stopped after deletion of the broker pod. The broker and both Flink jobs recovered. A database query found eight matching synthetic submissions in the broker-fault window without a status event. Keep the Kafka no-loss gate open until the exact submitted IDs are reconciled and the missing decisions are resolved through the documented recovery path.
- The follow-up database drill restored into scratch PostgreSQL in 17 seconds and finished verification in 29 seconds. Backup checksums and the restored audit chain verified. The backup contained no erasure events, so post-restore erasure replay remains open.
- A fresh post-broker smoke passed 31/31 API assertions and all six smoke checks, with one automated decision and no new enrichment DLQ messages. This confirms new traffic flows after recovery. It does not reconcile the eight submissions observed without status during the fault.
- A later PostgreSQL reconciliation of the same broker-fault window found eight matching synthetic applications and exactly one automated status per application. None was approved. Decisions arrived 345.6–350.8 seconds after the stored application creation time. No replay was needed. The original client ID list was incomplete, so a new drill with exact client-to-database reconciliation remains required.
- Golden parity passed for both live-routed bundle digests (champion 1 and challenger 2). Each bundle resolved 23 features and passed 1,000 golden rows with zero matrix/probability differences and zero SHAP additivity failures in the parity harness. This uses simulated Feast wire types and the exported XGBoost booster. Live Feast/Triton checks, shared holdout and signed promotion/rollback remain separate acceptance steps.
- MLflow links champion 1 to run `8966ad1daaaf49d7ad654d76c04af1df` and challenger 2 to `9698ec9cee3f45b688701fa7b8fea5fe`. Their stored AUCs are 0.76543 and 0.68547 respectively. The challenger is below the 0.72 promotion floor on its stored evaluation. These runs have not been evaluated together on one holdout.
- The repeated broker drill captured 12 distinct HTTP 201 application IDs at the client and found exactly one automated status per ID, with zero missing decisions and zero approvals without score. The replacement broker became Ready in 38.58 seconds. Debezium reported `UNASSIGNED` and an offset-reader error after the broker recovered. An operator restarted the Debezium deployment, after which it reported `RUNNING` and the cohort reconciled. This demonstrates recovery with operator intervention.
- The MLflow run for challenger 2 exposes a staged holdout and lineage files. Listing the champion 1 run exposed its validation report but no corresponding holdout or lineage artifact. The challenger holdout has not been shown to be independent of champion training. Keep the common-holdout comparison and promotion gates open.
- Post-drill smoke passed all six checks. In the erasure drill, the pre-erasure backup completed and the explicitly targeted synthetic identity was tombstoned. The deployed audit database rejected the drill helper's `ops` realm. Until an authoritative audit event is recorded and the pre-erasure backup is replayed, treat erasure recovery as unverified.
- Retrying the same synthetic erasure with audit realm `service` returned `already_erased=true`. The authoritative audit database contains one allowed erasure event for that fixture. The replay acceptance check targets its pre-erasure backup and remains open until the scratch restore verifies the tombstone and idempotent replay.
- The erasure replay drill restored the pre-erasure backup in 18 seconds and verified it in 37 seconds. Backup checksums, row counts, and the restored audit chain matched. Replay verified the authoritative audit chain and applied the synthetic fixture erasure once. The second replay applied zero changes. The scratch namespace was removed. This fixture had no documents, so object deletion remains outside the demonstrated scope.

## Reboot recovery

- Restarted the existing `mlops` profile and AWS Emulator. Full test-target Terraform apply returned an error. The scoped emulator recovery completed, recreated five KMS keys, synchronized External Secrets and rolled out the affected deployments. PostgreSQL and Kafka retained their lab volumes. No old applicant records were deleted.
- Resubmitted both Flink jobs from latest offsets using the lab runbook. Both reached `RUNNING`. The post-reboot smoke on a separate synthetic user passed 31 API assertions and six end-to-end checks, including one automated decision and no new enrichment DLQ. The initial smoke hit the 30-second timeout on `GET /api/v1/me/applications` for the reused load-test account, which remains a scaling issue to verify separately.
- Restored both Superset loopback forwards. Queries with the reporting readers returned 16 rows from the ClickHouse decision mart and 9 rows from the ops-db daily submission view. Grafana reported its database healthy, and Elasticsearch returned 74 recent API-gateway logs.

### Follow-up acceptance evidence

- Scoring revision `scoring-00011` loaded both routed bundles and resolved their features against the live Feast registry. A read of the post-reboot synthetic application populated 9 of 23 model inputs for each bundle. Both versions scored the fetched row in live Triton and passed SHAP additivity. A separate live Triton comparison on 25 golden rows per version measured maximum absolute probability errors of `1.34e-7` and `7.45e-9`. Evidence is under `model-parity/` in the lab release evidence directory. A fully populated online golden cohort and a complete cross-service trace remain open.
- The synthetic document erasure drill verified MinIO deleted the object. The deployed API left the object key in the application row. A patch clears the document columns after storage deletion succeeds, and a fresh synthetic fixture passed both checks when run with the patched service inside the lab API pod. The current API image still needs to be rebuilt and rolled out. The scratch restore drill ran with storage disabled, so it does not cover restoring document objects from a backup.
- Both Flink insert jobs remained `RUNNING`, Superset answered its health request, and all 15 BI unit tests passed. Managed MSK end-to-end acceptance still needs an isolated deployment or a tested rollback of the shared target. The managed overlay switches object storage and credentials along with Kafka.
