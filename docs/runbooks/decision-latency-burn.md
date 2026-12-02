# Submit-to-decision latency burn

**Notice.** `SloDecisionLatencyBurnFast` or `SloDecisionLatencyBurnSlow`: more than 5 percent of applications take over 15 seconds from submission to a visible decision. Metric `crs_submit_to_decision_seconds` is emitted by the decision recorder ([SLOs](slo.md)); the portal probe alert `CreditPortalProbeLate` is a second signal.

**What already happens.** Late applications are still decided. Nothing is approved without a score.

**Do.**
1. Find the slow stage. Open Grafana "Credit decisions · Operations": Kafka backlog by consumer group, then champion inference p95.
2. Backlog on one group: check that consumer for errors and rebalances (`kubectl -n data-services logs`), see [DLQ re-drive](dlq-redrive.md) if dead letters grew.
3. Inference p95 high: [scoring down](scoring-down.md) steps 1 to 3.
4. Everything is slow at once: check node CPU (`kubectl top nodes`) and ClickHouse CPU before scaling anything.

**Confirm.** Backlog drains, the next portal probe meets 15 seconds, the 5m latency error ratio falls under the budget.
