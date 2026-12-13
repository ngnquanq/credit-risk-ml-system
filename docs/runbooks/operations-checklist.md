# Operations checklist

Two jobs in one page: **Part A** builds a correct mental model of the system, **Part B** keeps it running. Every item names where to look and what evidence counts as done. Part A is done once per person; Part B is repeated before a release, after a lab reboot and monthly.

For the go/no-go gate of a release candidate use the [release checklist](../release/checklist.md). For an alert that is firing use the [runbook index](README.md).

## Part A. Understand the system

The goal: tell the story of one loan application from submission to decision, name the components it touches, and say what you would see if any step failed.

### A1. Know what the system is for

| Item | Where | Done when |
|---|---|---|
| Read the business outcomes and epics and state the three main goals in your own words | [`01-business/`](../01-business/business-outcomes.md), [`02-product/epics.md`](../02-product/epics.md) | You can explain why decisions must be fast, auditable and never auto-approved on error |
| Know who uses it: applicant, staff (officer, risk, validator), operator | [C4 context](../architecture/c4/docs/02-context-and-containers.md) | Each user group and its entry point is listed |
| Read the resilience and identity handoffs | [E15](../03-handoff/E15-resilience-failover.md) | You know the commitments: lost = 0, no auto-approval on fault, RPO 5 minutes, RTO 15 minutes |

### A2. Read the architecture from the outside in

| Item | Where | Done when |
|---|---|---|
| Context, then the five container views, then the component views | [Architecture reading path](../architecture/README.md) | You can redraw intake, feature pipeline and scoring from memory |
| Tell the two arrow styles apart: request-driven (caller to the one called) and message-driven (direction of the message) | Subtitle of each view in [diagrams](../architecture/diagrams/README.md#how-to-read-them) | From an arrow you can say whether it is synchronous |
| Know the three environments: dev (Minikube), test (AWS Emulator), prod (real AWS) | [Deployment](../architecture/c4/docs/06-deployment.md), [environments](../architecture/environments.md), [ADR-0021](../adr/0021-environments-dev-test-on-aws-emulator-prod-on-aws.md) | You know the AWS target state is Proposed and has not run on real AWS |
| Read the findings register | [Findings](../architecture/c4/docs/07-findings.md) | You can name the five largest risks and whether each is mitigated |

### A3. Run a small system

| Item | Command or file | Done when |
|---|---|---|
| Follow the first lab | [`learn/first-lab.md`](../learn/first-lab.md) | An environment is running and you submitted one application through the API |
| Check tools before deploying | `make k8s-preflight` | No tool or interpreter is missing |
| Bring up or inspect the test environment | `make test-env-up` (safe to re-run), then `make test-env-status` | Minikube, emulator, main deployments and Flink jobs are all green |
| Run end to end | `make test-env-e2e` | API flow, one decision per application, readiness, DLQ, PII and Triton checks pass |

### A4. Follow one application through every component

The most important exercise: it proves you understand the real flow, not only the diagrams.

| Step | Where to look | Done when |
|---|---|---|
| Submit an application, then find the new row in `loan_applications` | Loan API writes through PgBouncer to Operations PostgreSQL | You see the row with its applicant id |
| See the change event on `hc.applications.public.loan_applications` | Kafka UI, or `make pf-kafka` and a local consumer | You see the message Debezium wrote |
| See the three feature groups arrive: `hc.application_features`, `hc.application_ext`, `hc.application_dwh` | Three producers: Flink CDC job, Flink bureau job, DWH consumer | Each topic has a record for the application |
| See `hc.feature_ready` (or `hc.feature_timeout`) for it | Feast materialiser emits when all three groups are present or the deadline passes | You know a missing group ends in manual review |
| See the decision on `hc.scoring` and the status row | Scoring publishes the event; the decision recorder writes one row per event | You know why it is written once (idempotent by event id) and why the offset is committed after the write |
| Break a step on purpose and watch | `make chaos-drill TARGET=scoring` (lab or test only) | The application lands in manual review with reason `scoring_unavailable`; nothing is auto-approved during the fault |

### A5. Understand the data contracts

| Item | Where | Done when |
|---|---|---|
| Topic names are defined in one place | `contracts/topics/topics.env`, read through the `shared-topics` ConfigMap | You know which files change when a topic is added |
| Feature catalogue and sensitivity | `contracts/feature_catalog`; the feature set `v2-no-gender` drops `CODE_GENDER` | You can explain why some features may not drive a decision |
| Loan API contract | `contracts/openapi` | You know which endpoints need a token and which need an API key |

### A6. Understand the model lifecycle

| Item | Where | Done when |
|---|---|---|
| Trace drift alert to retrain to new champion | [Model lifecycle diagram](../architecture/diagrams/README.md#model-lifecycle): Prometheus, Alertmanager, drift-receiver, Airflow `evaluate_credit_retraining`, Kubeflow, MLflow, promoter | You know the DAG only registers a candidate and never promotes it |
| Know the only writer of champion and challenger routing | The promoter writes the `scoring-routing` ConfigMap; scoring and monitoring only read it | You can say why that is a single writer |
| Read the PSI breach runbook | [`score-psi-breach.md`](score-psi-breach.md) | You know the first step when `CreditRiskScoreDrift` fires |

### A7. Understand security and keys

| Item | Where | Done when |
|---|---|---|
| Read the threat model and the control mapping | [`threat-model.md`](../security/threat-model.md), [`nist-control-mapping.md`](../security/nist-control-mapping.md) | You can point to a control for each major risk |
| Know how PII is encrypted and who holds the keys | [`key-management.md`](../security/key-management.md): the base configuration wraps keys locally; KMS is used in the `eks-oss` and `aws-managed` targets | You know what happens to old PII if the key is lost |
| Read the key-compromise runbook | [`key-compromise-runbook.md`](../security/key-compromise-runbook.md) | You know the first three steps when a key may be exposed |

## Part B. Keep it running

Each item needs concrete evidence. The aim is to repeat them: before a release, after a reboot, monthly.

### B1. Build and test gates

| Item | Command or file | Done when |
|---|---|---|
| Local gate: lint, tests, unchanged contracts | `make check` | Green on the branch about to merge |
| Reporting data path | `make reporting-test` | Green |
| CI runs tests and security scans | GitHub Actions: test jobs, security jobs, C4 check | The latest run on master is green |
| No dead code, every image pinned by digest, no `:latest` | `ruff --select F`, `vulture --min-confidence 80`; section 1 of the [release checklist](../release/checklist.md) | A log is attached |

### B2. Environment health

| Item | Command or file | Done when |
|---|---|---|
| Overall state | `make test-env-status` (test) or `make lab-status` (lab) | Every deployment has its expected replicas |
| After a lab reboot: restore the emulator | `make lab-emulator-restore`. A restarted emulator has empty Secrets Manager and KMS and a new CA; old PII cannot be decrypted until restored | KMS, secrets, the CA ConfigMap and External Secrets are loaded again |
| After a reboot: resubmit the Flink jobs | [`flink-restore.md`](flink-restore.md). Without them there are no decisions | Jobs are RUNNING |
| BI is alive | `make bi-status` | Containers are healthy and dashboards answer |

### B3. Data flow is healthy

An asynchronous system fails quietly: no HTTP 500, only applications that never get a decision.

| Item | Where | Done when |
|---|---|---|
| Consumer lag is low for the bureau consumer, the feature consumer and the decision recorder | Kafka exporter, Grafana, KEDA ScaledObject (lag trigger) | Lag returns to 0 after load drops |
| Dead-letter topics are empty: `hc.enrichment.dlq`, `hc.scoring.dlq`, `hc.decisions.dlq` | [`dlq-redrive.md`](dlq-redrive.md); `scripts/ops/replay_dlq.py` | Nothing is left after an incident |
| Feature timeouts are rare and coverage is stable | [`feature-coverage-drop.md`](feature-coverage-drop.md) | You know the normal range and who acts when it is exceeded |
| Warehouse publishing is fresh | [`warehouse-publish-stale.md`](warehouse-publish-stale.md) | Marts are published on schedule |

### B4. The model is monitored

| Item | Where | Done when |
|---|---|---|
| The daily monitoring report is fresh | CronJob `model-monitoring`; [`monitoring-stale.md`](monitoring-stale.md) | Today's report is in the `credit-risk-snapshots` bucket |
| Reporting publish ran and the dashboards updated | CronJob `reporting-publish` writes the ClickHouse monitoring tables | The four read-only dashboards show new data |
| A drift alert reaches its receiver and the channel | Alertmanager to drift-receiver, then Discord if `make k8s-discord-webhook` was run; fire a test alert | The receiver logged it, the Discord channel shows it (red alerts ping the role) and, if enabled, an `evaluate_credit_retraining` run exists |
| The alert path itself is alive | An "Alert path alive" message arrives in the channel every 6 hours; `DriftReceiverDiscordFailing` and `AlertPathSilent` are quiet and `AlertPathHeartbeat` is firing; see [alert delivery](alert-delivery.md) | The latest heartbeat is under 7 hours old and Discord deliveries are 2xx |
| Champion, routing and Triton agree | `scoring-routing` ConfigMap against the model loaded in Triton | The same version in both places |

### B5. Fail and recover

| Item | Command or file | Done when |
|---|---|---|
| Failover drills for scoring, one Kafka broker, the operations database, the API, the decision recorder and Keycloak | `make chaos-drill TARGET=scoring`, `kafka-1`, `ops-db`, `api`, `decision-recorder`, `keycloak-0` | A report in `reports/drills/` shows lost = 0 and auto-approved during fault = 0, made within the last 30 days |
| Database restore drill | `make restore-drill` or `make k8s-ops-db-restore-drill` | RPO at most 5 minutes, RTO at most 15 minutes |
| Database backups run | `make k8s-ops-db-backup-now` | A dump dated today is in the `ops-db-backups` bucket |
| PII key backup and restore | `make k8s-key-restore-drill`; [`key-backup-restore.md`](key-backup-restore.md) | A sample decrypts after restore |

### B6. Security on a schedule

| Item | Where | Done when |
|---|---|---|
| Secret, SAST, dependency and image scans show nothing high | [CI security gate](../security/ci-security-gate.md) | No high finding without a signed exception |
| Certificates are valid and renew themselves | cert-manager with the internal CA | You know the expiry of the nearest leaf certificate |
| NetworkPolicies default to deny | `kubectl get netpol -A` | Every application namespace has a default deny |
| The audit chain is intact | The decision recorder's daily verification; metric `audit_chain_ok` | The value is 1 |
| Secrets enter through External Secrets and are not edited by hand | ExternalSecrets refresh hourly and overwrite manual edits | To change a secret, change the source and let ESO sync |

### B7. Observable, with an owner

| Item | Where | Done when |
|---|---|---|
| Every alert has a runbook | [Runbook index](README.md); [`slo.md`](slo.md) names owners and error budgets | No alert links to a missing page |
| Each alert has been seen firing in a drill | Consumer lag, DLQ growth, `audit_chain_ok`, under-replicated partitions, review queue above 50 | You have a screenshot or log of it firing |
| Traces, metrics and logs arrive | Jaeger (Loan API, decision recorder, scoring), Prometheus and Grafana, Filebeat to Elasticsearch | You can find the trace of an application submitted just now |

### B8. Release gate

| Item | Where | Done when |
|---|---|---|
| Fill the go/no-go checklist for each release candidate | Copy the [release checklist](../release/checklist.md) to `docs/release/<version>.md`; sign UAT with the [template](../release/uat-signoff-template.md) | Every row has an evidence path and a signature |
| Write the rollback plan: previous image digests and previous model version | Sections 4.6 and 6 of the release checklist | Recorded before deploying |
| The credit-policy approval is signed by the authorised approver | Do not fill it in on their behalf; leave it empty until they approve | The approver has signed |

### B9. Known gaps (read, do not tick)

- There is no CD pipeline that pushes images to ECR by digest, no automatic rollback and no image signing. Deploys are make targets and manually run Terraform.
- The AWS target ([ADR-0031](../adr/0031-one-aws-target-state-by-well-architected-pillars.md)) is Proposed and has not run on real AWS. The emulator simulates AWS rather than proving its behaviour: the load balancer and API Gateway cannot forward traffic, and SageMaker is simulated.
- Drift alerts can be posted to one Discord channel, but there is no acknowledgement, on-call schedule or escalation (a failed post is retried by Alertmanager, and a 6-hourly heartbeat shows the path is alive, but both use the same path), and the policy-review package itself is generated but not sent as a file. Live drift reports are not yet enough evidence to qualify a retrain automatically. Delivery through SNS to a person is only a design.
- The producers and consumers of `hc.scoring.dlq` and `hc.decisions.dlq` are not established beyond the decision recorder. `hc.application_pii` is reserved and has no writer. The producer of `hc.application_dwh` is inferred from the topic contract.
- Karpenter and SNS exist only in the target design, not in the repository.
- After a lab reboot the emulator is empty and the Flink jobs are gone. If B2 is skipped the system looks alive but produces no decisions.
