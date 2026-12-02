# Score PSI breach

**Notice.** `CreditRiskScoreDrift` (`model_monitoring_score_psi` at or above 0.25 with at least 100 scored events) or `ModelMonitoringDrift` (overall status shift). The champion's score distribution moved away from its training bins.

**What already happens.** Nothing changes in decisions. The retraining Airflow gate needs two reports and a labelled-snapshot quality check before it trains a candidate.

**Do.**
1. Open the monitoring report of the latest run; read sample count, `model_monitoring_csi` per feature and `model_monitoring_input_missing_rate`.
2. Missing or invalid inputs rising: it is a data problem, go to [feature coverage drop](feature-coverage-drop.md) and fix upstream first. Retraining on broken inputs makes it worse.
3. Inputs healthy: the population moved. Check whether a cohort, channel or policy changed (review mix, thin-file share, see [thin-file spike](thin-file-spike.md)).
4. Record the signal, report and decision in the model tracking record. Promotion stays behind the human approval gate.

**Confirm.** The next daily report is below 0.25 or a candidate is in review with the evidence linked.

**Do not** swap the champion alias to silence the alert.
