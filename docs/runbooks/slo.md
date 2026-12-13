# Service level objectives and error budget policy

Method: Google SRE Workbook chapters 2 and 5. Window: 28 days rolling. **All targets are proposed**, chosen from the load-test results and not yet agreed with a business owner. Rules: `platform/foundation/observability/monitoring/rules/slo.yaml`. Panels: "Credit decisions · Operations" in Grafana.

## SLOs

| SLO | SLI (good events / valid events) | Proposed target | Budget | Metric status |
| --- | --- | --- | --- | --- |
| API availability | Non-5xx responses to application submissions | 99.5% | 0.5% (about 3.4 h per 28 days) | Emitted by loan-api `/metrics` (ServiceMonitor `api-service`): `crs_api_http_requests_total{route="applications_submit",code}` |
| Recorded decision latency | Recorder observations at or below 15 s divided by all recorder observations | 95% | 5% | The decision recorder observes `crs_submit_to_decision_seconds` after inserting a first automated decision and reading the submission timestamp (PodMonitor `decision-recorder`, port 9102). |
| Decision completeness | Scoring requests that produced a score, of decided plus unavailable (invalid requests excluded as client faults) | 99% | 1% | Emitted today: `scoring_requests_total{outcome}` |

Why these numbers. Latency: the 100/s load test ([2026-11-28](../03-handoff/loadtest-2026-11-28-after-fixes.md)) measured first-decision p95 of 3.86 s and max 4.85 s, and the portal target is 15 s, so 15 s at 95% leaves a wide margin and matches the existing probe alert. Availability: the same test saw 7.5% connection errors only beyond the 100/s limit, and the lab runs two API replicas, so 99.5% is demanding but reachable. Completeness: every unavailable score becomes a manual referral (safe but costly), and 1% keeps the review queue manageable. Revisit all three after one month of real data.

The recorder SLI supports internal diagnosis. Missing decisions add no histogram observations, and browser delays occur after the measured interval. Reconcile [accepted submissions against the decision deadline](decision-latency-burn.md#accepted-submission-reconciliation) and measure [portal-visible release acceptance](../03-handoff/delivery-reconciliation.md#o1-portal-visible-release-acceptance) separately.

A referral with a reason (for example thin file or features incomplete) is a correct outcome and counts as good for completeness only when it is a deliberate policy referral; `unavailable` is the failure case.

## Burn-rate alerts

Per SLO, two alerts that each need a long and a short window above the threshold (the short window makes it reset quickly):

| Alert | Windows | Burn rate | Threshold on error ratio | Tier, severity |
| --- | --- | --- | --- | --- |
| `Slo*BurnFast` | 1 h and 5 m | 14.4x | 14.4 x budget | 1, critical (page) |
| `Slo*BurnSlow` | 6 h and 30 m | 6x | 6 x budget | 2, warning (ticket) |

14.4x spends 2% of the 28 day budget in an hour; 6x spends 5% in 6 hours. Recording rules `slo:<name>:error_ratio_rate{5m,30m,1h,6h,28d}` and `slo:<name>:error_budget_remaining` feed the alerts and the panels.

## Alert ownership

Every alert we own carries `owner` (platform, data or model), `tier` (1 page now, 2 ticket within a working day, 3 review weekly) and a `runbook_url` annotation to a file in this folder. `tests/unit/observability/test_alert_ownership.py` enforces it. An alert without a runbook with immediate steps is not actionable and belongs on a dashboard instead; none of the current ones were demoted.

| Alert | Owner | Tier | Runbook | Depends on a metric not yet emitted |
| --- | --- | --- | --- | --- |
| SloApiAvailabilityBurnFast / Slow | platform | 1 / 2 | [api-5xx-burn](api-5xx-burn.md) | no, emitted by loan-api |
| SloDecisionLatencyBurnFast / Slow | platform | 1 / 2 | [decision-latency-burn](decision-latency-burn.md) | no, emitted by the decision recorder |
| SloDecisionCompletenessBurnFast / Slow | model | 1 / 2 | [scoring-down](scoring-down.md) | no |
| CreditScoringUnavailable | model | 1 | [scoring-down](scoring-down.md) | no |
| CreditRiskScoreDrift, ModelMonitoringDrift | model | 2 | [score-psi-breach](score-psi-breach.md) | no |
| OverrideCeilingBreach | model | 2 | [override-ceiling](override-ceiling.md) | no |
| FeatureCoverageDrop, FeatureReadinessTimeouts | data | 2 | [feature-coverage-drop](feature-coverage-drop.md) | no |
| ThinFileShareSpike | data | 2 | [thin-file-spike](thin-file-spike.md) | yes, `crs_decisions_total{reason}` |
| DeadLetterTopicGrowing | data | 2 | [dlq-redrive](dlq-redrive.md) | no |
| CreditPortalProbeLate, CreditPortalProbeSubmitFailed | platform | 2 | [portal-probe-failed](portal-probe-failed.md) | no |
| CreditWarehousePublishStale | data | 3 | [warehouse-publish-stale](warehouse-publish-stale.md) | no |
| ModelMonitoringReportStale, KafkaExporterDown | data, platform | 3 | [monitoring-stale](monitoring-stale.md) | no |

The API and latency rules read live metrics. `ThinFileShareSpike` still depends on a metric not yet emitted and stays silent (no data) until the `crs_decisions_total{outcome,reason}` counter from the bureau-seam work exists. The request counter labels the route by name (`applications_submit`, never the raw path) and counts every status the client gets, including 503 (a dependency is down, with Retry-After) and 429 (ingress rate limit, which is not counted here because nginx answers it before the API).

## Error budget policy

Evaluated weekly by the service owner from `slo:*:error_budget_remaining`.

| Budget remaining | What happens |
| --- | --- |
| Above 50% | Normal delivery. |
| 25% to 50% | Reliability work is first in the queue; risky releases need a rollback plan written in the pull request. |
| Below 25% | Only reliability fixes, security fixes and revertible changes ship. Model promotions wait unless the promotion fixes the burn. |
| Spent (0% or less) | Feature releases and model promotions stop for that service until the 28 day budget is positive or the owner records an accepted exception. A blameless review is written within 5 working days and linked from the release checklist. |

A single incident that spends more than 20% of a budget always gets a review. Planned drills (`make chaos-drill`) are excluded from the budget when the drill report in `reports/drills/` lists the time range. Targets and this policy are proposals until the product owner signs them off.
