# Testing, drift and incident response

A drift alert gives the team a reason to investigate. It can reflect a faulty input, a change in the applicant population, or a change in how inputs relate to repayment. Retraining before identifying the cause can teach the candidate to reproduce a broken upstream transformation.

## Test the decision path under load

In the first lab ramp, 50 submissions/s stayed stable. At 100/s the API still accepted submissions while downstream lag and decision latency grew. After changes to ClickHouse sort keys and event handling, the next run sustained 100 submissions/s. The API saturated at 150 submissions/s. These results apply to the tested configurations on a shared Minikube host. Compare decision latency, lag and error rate together.

[Baseline load test](../03-handoff/loadtest-2026-11-27-full-flow.md) · [Retest after fixes](../03-handoff/loadtest-2026-11-28-after-fixes.md) · [Service objectives](../runbooks/slo.md)

## Start the investigation where the evidence lives

Grafana shows operational and model monitoring metrics. Kibana gives operators a place to investigate service logs and failure timing. The monitoring job publishes model evidence from score distributions and available decision-time feature bins. With limited feature coverage, feature-level drift can remain inconclusive even when score bins are populated.

Suppose score drift appears just after a bureau pipeline deployment and one feature's missing rate jumps. First check schema, freshness and missingness, then confirm how scoring handled the input. Have the data owner repair a verified upstream defect and compare the post-repair distribution. If the shift persists after checks pass, the model owner can investigate changes in cohort mix and evaluate candidates against appropriate outcomes.

Airflow evaluates retraining conditions and can submit a training run through Kubeflow. The drift drill documents the evidence from that path. Training submission, holdout evaluation, and promotion approval each need a separate result.

[Monitoring implementation](../../services/model-lifecycle/monitoring) · [Retraining logic](../../services/warehouse-orchestration/retraining_logic.py) · [Drift drill](../architecture/drift-retraining-evidence.md) · [Score drift runbook](../runbooks/score-psi-breach.md)
