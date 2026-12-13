# Current state and release evidence

Evidence cutoff: 5 December 2026. The lab used Minikube, the AWS Emulator for selected AWS APIs, in-cluster Kafka and MinIO. The release candidate was based on `e76cded`. The [delivery reconciliation](delivery-reconciliation.md) has the detailed acceptance history and ADR mapping.

| Area | Verified in the lab | Remaining release evidence |
| --- | --- | --- |
| Intake through decision | Post-reboot smoke passed 31 API assertions and six pipeline checks with a fresh synthetic user. Both Flink jobs were running. One automated decision was recorded and no new enrichment dead letter was observed. | Repeat performance acceptance on the intended release candidate. Investigate list latency for the previously reused load-test account. |
| Serving | Live Feast → Triton scored the same synthetic profile with champion v1 and challenger v2. Both had 9/23 inputs populated. A separate test exercised 25 golden rows per version through live Triton. | Full-coverage online golden cohort, correlated cross-service trace and signed promotion and rollback evidence. |
| Model governance | Stored challenger AUC was 0.68547, below the `min_auc` promotion floor (default 0.70). Challenger stayed in shadow. | Compare both models on one independent, frozen holdout and report fairness by approved cohorts. Obtain policy and risk sign-off. |
| Backup and erasure | Scratch restore replay verified the audit chain and applied the synthetic erasure once. A separate live drill deleted a synthetic MinIO document. The API image left its database pointer behind. A service patch cleared the pointer on a fresh lab fixture. | Roll out the patched API image and verify through the normal API entry point. Exercise object recovery where backup scope includes documents. |
| BI and observability | Reporting users queried ops-db and ClickHouse. Grafana and the Elasticsearch backend responded. Fifteen BI unit tests passed and Superset answered its health endpoint. | Verify every dashboard panel with the intended role and fixture. Verify trace continuity across the decision path. |
| Deployment | The active lab used the `eks-oss` test target. Emulator probes covered selected S3, KMS, Secrets Manager and Kafka operations. | Run managed MSK application acceptance with an isolated deployment or rehearsed rollback. Complete real AWS verification for both production targets. |

## Business impact

Use recorded application history for approval and manual review rates. Use paired champion and challenger decisions on the same applications for policy swap-in and swap-out estimates. Report the denominator and the share of applications with both scores. Shadow swap-ins may have no observed loan outcomes when the active policy declined those applicants.

Booking and delinquency require linked funding and repayment events. Report vintages at equal time on book, with the observed-account denominator and cohort maturity. Validate a realized impact claim with mature outcomes and an appropriate comparison design. Label synthetic and shadow data in reports and dashboards.

[Business outcomes](../01-business/business-outcomes.md) · [BI recovery](lab-bi-recovery.md) · [Release checklist](../release/checklist.md) · [Codebase guide](../architecture/codebase-guide.md)
