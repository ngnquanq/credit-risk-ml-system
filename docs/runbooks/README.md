# Runbooks

One page per failure mode in [E15 §5](../03-handoff/E15-resilience-failover.md#5-data-contracts). Each lists how you notice, what the system already does on its own, what you do, and how you confirm recovery. The rule behind all of them: while something is broken, applications go to manual review, never to an automatic approval.

Looking for the routine checks instead of an alert? Use the [operations checklist](operations-checklist.md).

| Runbook | Trigger |
|---|---|
| [Scoring down](scoring-down.md) | `decisions_total{reason="scoring_unavailable"}` rising, DLQ growing |
| [Kafka broker lost](kafka-broker-lost.md) | Under-replicated partitions > 0 |
| [Database failover](db-failover.md) | CloudNativePG primary changed, API 5xx spike |
| [Keycloak down](keycloak-down.md) | Sign-in errors, `/health/ready` failing |
| [Re-drive a dead-letter queue](dlq-redrive.md) | `hc.decisions.dlq` or `hc.scoring.dlq` not empty after an incident |
| [SLOs and error budget](slo.md) | Targets, burn-rate alerts, alert ownership, what stops when the budget is spent |
| [API 5xx burn](api-5xx-burn.md) | `SloApiAvailabilityBurn*` |
| [Decision latency burn](decision-latency-burn.md) | `SloDecisionLatencyBurn*`, `CreditPortalProbeLate` |
| [Portal probe failed](portal-probe-failed.md) | `CreditPortalProbeLate`, `CreditPortalProbeSubmitFailed` |
| [Score PSI breach](score-psi-breach.md) | `CreditRiskScoreDrift`, `ModelMonitoringDrift` |
| [Feature coverage drop](feature-coverage-drop.md) | `FeatureCoverageDrop`, `FeatureReadinessTimeouts` |
| [Thin-file spike](thin-file-spike.md) | `ThinFileShareSpike` |
| [Key compromise](../security/key-compromise-runbook.md) | A PII, signing or credential key is suspected leaked (security) |
| [Override ceiling](override-ceiling.md) | `OverrideCeilingBreach` |
| [Warehouse publish stale](warehouse-publish-stale.md) | `CreditWarehousePublishStale` |
| [Monitoring stale](monitoring-stale.md) | `ModelMonitoringReportStale`, `KafkaExporterDown` |
| [Flink restore after a reboot](flink-restore.md) | Flink jobs gone after a node or JobManager restart |
| [Alert delivery failing or silent](alert-delivery.md) | `DriftReceiverDiscordFailing`, `AlertPathSilent`, or the 6-hourly heartbeat message missing |

Routine and policy pages that are not tied to one alert:

| Runbook | Use |
|---|---|
| [Operations checklist](operations-checklist.md) | Routine checks |
| [Credit-risk signals and actions](credit-risk-signals.md) | What each credit-risk signal means and who acts |
| [Review credit decision cutoffs](policy-review.md) | Policy review and sign-off |
| [Adverse-action reasons](adverse-action.md) | Reason codes given to applicants |
| [Key backup and restore](key-backup-restore.md) | Keys and certificates |

Drills: `make chaos-drill TARGET=…` and `make restore-drill` write reports to `reports/drills/`, which the [release checklist](../release/checklist.md) links.
