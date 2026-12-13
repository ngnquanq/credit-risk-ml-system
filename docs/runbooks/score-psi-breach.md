# Score PSI breach

**Notice.** `CreditRiskScoreDrift` (`model_monitoring_score_psi` at or above 0.25 with at least 100 scored events) or `ModelMonitoringDrift` (overall status shift). The champion's score distribution moved away from its training bins.

**Where you hear about it.** When the Discord webhook is configured (`make k8s-discord-webhook`), the alert is posted to the alert channel with the model, PSI, impact, next step and a link to this page. A red alert (tier 1 or sustained score drift) pings the configured role; a resolved alert posts a green message. Without the webhook the alert is only in the `drift-receiver` log. If a post fails Alertmanager retries, so you may see the same alert twice; see [alert delivery](alert-delivery.md). Acknowledge by replying in the channel; there is no automatic acknowledgement or escalation.

**What already happens.** Nothing changes in decisions. The retraining Airflow gate needs two reports and a labelled-snapshot quality check before it trains a candidate.

**Do.**
1. Open the monitoring report of the latest run; read sample count, `model_monitoring_csi` per feature and `model_monitoring_input_missing_rate`.
2. Missing or invalid inputs rising: it is a data problem, go to [feature coverage drop](feature-coverage-drop.md) and fix upstream first. Retraining on broken inputs makes it worse.
3. Inputs healthy: the population moved. Check whether a cohort, channel or policy changed (review mix, thin-file share, see [thin-file spike](thin-file-spike.md)).
4. Record the signal, report and decision in the model tracking record. Promotion stays behind the human approval gate.

**Confirm.** The next daily report is below 0.25 or a candidate is in review with the evidence linked.

**Do not** swap the champion alias to silence the alert.
