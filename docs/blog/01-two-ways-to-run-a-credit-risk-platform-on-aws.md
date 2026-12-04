# Two ways to run a credit-risk platform on AWS

A credit decision has to survive more than a model prediction. The platform needs to tie that decision to the features, model and policy that produced it. Operators also need to investigate input drift, evaluate a challenger and recover the decision record after a failure. This project exercises those workflows on a Kubernetes lab with synthetic applications.

## One application, two deployment targets

Both targets use the same application code and event contracts. Target overlays select where state lives and how services authenticate.

| Layer | EKS with open-source data services | EKS with managed AWS data services |
| --- | --- | --- |
| Operational database | PostgreSQL in Kubernetes | Amazon RDS for PostgreSQL |
| Event streaming | Kafka in Kubernetes | Amazon MSK |
| Online feature storage | Redis in Kubernetes | Amazon ElastiCache |
| Object storage | MinIO | Amazon S3 |

The open-source target gives the team control over the stateful services and responsibility for their upgrades, recovery and capacity. The managed target shifts some of that work to AWS. The project has yet to run both targets under an identical AWS workload, so the relative cost and operational effort are open questions. [Deployment target decision](../adr/0020-two-deployment-targets-one-trunk.md)

## A drift alert starts an investigation

The monitoring flow distinguishes input defects, feature drift and score drift. A score-drift alert opens an Airflow evaluation. The evaluation requires two recent, non-overlapping windows with adequate volume and healthy inputs. Training also requires an eligible snapshot with new outcome labels.

In the lab, the no-new-labels case produced a policy review package and created zero training runs. A separate labelled drill snapshot produced one successful Kubeflow Pipelines run and one MLflow model version without an alias. Replaying the same trigger reused the run. This drill used synthetic evidence and a lab-only exception for the legacy champion’s missing training-data checksum. [Drift and retraining drill](../03-handoff/lab-drift-retraining-drill-2026-12-02.md)

## What the lab measured

| Exercise | Observed result |
| --- | --- |
| Application throughput | The Minikube lab sustained 100 applications per second in one load test. First-decision latency at that rate was 3.17 seconds p50 and 3.86 seconds p95. |
| Database recovery | A PostgreSQL backup from MinIO restored into an isolated instance in 26 seconds. Verification finished in 37 seconds. Checksums and table counts matched, and the restored audit chain verified. |
| Feature transform comparison | ClickHouse/dbt and Flink UDF outputs matched across 50 records and 53 bureau features. The comparison covered the transforms. Full parity through Feast and the scoring input remains open. |

These results describe the lab workloads and configurations used for each exercise. The restore was performed without continuous writes, so recovery point under write load remains unmeasured. [Load-test report](../03-handoff/loadtest-2026-11-28-after-fixes.md) · [Recovery drill](../03-handoff/delivery-reconciliation.md#lab-evidence-update)

## What the BI results support

The dashboard reconciles observed decision counts between the operational database and ClickHouse. In one synthetic lab cohort, they agreed on all 44,651 decisions. Shadow coverage was 2,929 paired outcomes out of 17,619 eligible automated champion decisions, or 16.6%. The paired population is the denominator for champion and challenger comparisons. Coverage is shown alongside these results so readers can see how much of the eligible population contributed to them.

Shadow comparisons can show which decisions would change under a candidate policy. Estimates of booking, delinquency or loss require observed outcomes, cohorts with adequate follow-up and a comparison design. [Delivery reconciliation](../03-handoff/delivery-reconciliation.md)

## What remains to be measured

The production Kafka TLS and SCRAM overlays passed render and unit checks. The secure connection and ACL behavior are still pending runtime validation in a separate environment. A head-to-head AWS comparison would use the same workload and measure decision latency, stable throughput, recovery, operating effort and cost per 1,000 decisions.
