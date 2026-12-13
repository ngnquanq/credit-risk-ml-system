# Submit-to-decision latency burn

The decision recorder observes `crs_submit_to_decision_seconds` when it successfully inserts a first automated decision row and can read the submission timestamp. The latency SLI is the fraction of those observations recorded within 15 seconds. Pending applications with no decision row contribute no observation. Portal polling and browser rendering occur outside this interval.

| Alert | Late share among recorded decisions | Windows | Hold |
|---|---|---|---|
| `SloDecisionLatencyBurnFast` | Above 72% in both windows | 1 hour and 5 minutes | 2 minutes |
| `SloDecisionLatencyBurnSlow` | Above 30% in both windows | 6 hours and 30 minutes | 2 minutes |

The proposed error budget is 5% over 28 days. See the [SLO policy](slo.md) for the budget and the [portal probe runbook](portal-probe-failed.md) for browser symptoms.

## Triage

1. Run the deadline reconciliation below for the affected interval. Check Grafana's Credit decisions Operations dashboard for Kafka backlog by consumer group and champion inference p95.
2. For consumer backlog, check errors and rebalances. If dead letters grew, follow the [DLQ procedure](dlq-redrive.md).
3. For high inference latency, bundle errors or an unavailable model, inspect the [scoring decision path](scoring-down.md#diagnose-the-decision-path). When several stages slow together, check node utilization (`kubectl top nodes`) and ClickHouse CPU.
4. Confirm that backlog drains and missing and late outcomes return to baseline. Verify a fresh portal journey reaches its visible outcome within 15 seconds, then check the recorder error ratio and alert recovery.

## Accepted submission reconciliation

For an internal deadline check, use the operational database. Define a cohort of newly accepted applications by a half-open UTC submission interval. Use the persisted application timestamp, one row per accepted application, and wait at least 15 seconds past the end of the cohort. Count the first recorded disposition (`approved`, `rejected` or `manual_review`) from the status log. Intermediate workflow statuses do not qualify.

Replace the timestamps below with the incident or smoke cohort bounds. The late and missing counts are both deadline misses. Re-run with the same bounds to see how many missing outcomes eventually arrived.

```sql
WITH accepted AS (
    SELECT sk_id_curr, created_at AS accepted_at
    FROM loan_applications
    WHERE created_at >= TIMESTAMPTZ '2026-12-01 10:00:00+00'
      AND created_at <  TIMESTAMPTZ '2026-12-01 10:10:00+00'
      AND created_at <= CURRENT_TIMESTAMP - INTERVAL '15 seconds'
), first_outcome AS (
    SELECT a.sk_id_curr, a.accepted_at, MIN(s.created_at) AS decided_at
    FROM accepted AS a
    LEFT JOIN application_status_log AS s
      ON s.sk_id_curr = a.sk_id_curr
     AND s.created_at >= a.accepted_at
     AND s.status IN ('approved', 'rejected', 'manual_review')
    GROUP BY a.sk_id_curr, a.accepted_at
)
SELECT COUNT(*) AS accepted,
       COUNT(*) FILTER (WHERE decided_at <= accepted_at + INTERVAL '15 seconds') AS on_time,
       COUNT(*) FILTER (WHERE decided_at > accepted_at + INTERVAL '15 seconds') AS late,
       COUNT(*) FILTER (WHERE decided_at IS NULL) AS missing
FROM first_outcome;
```

Report `on_time / accepted` and retain the raw counts. An empty cohort has no rate. This database check can find accepted applications that the recorder histogram misses. Use the [release acceptance procedure](../03-handoff/delivery-reconciliation.md#o1-portal-visible-release-acceptance) for the applicant-visible measurement.
