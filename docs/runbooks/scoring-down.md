# Scoring down

Open this runbook for `SloDecisionCompletenessBurnFast`, `SloDecisionCompletenessBurnSlow`, or `CreditScoringUnavailable`. Use the scoring DLQ growth and review queue to assess impact.

## Diagnose the decision path

1. Inspect the Knative Service, its revisions, and the Eventing path in `kserve`. Compare the latest created and ready revision and check which revision receives traffic. Describe the affected revision and check its pod events and scoring logs for missing images, readiness failures, bundle verification errors and Feast errors.

   ```bash
   kubectl -n kserve get ksvc scoring
   kubectl -n kserve get revisions -l serving.knative.dev/service=scoring
   kubectl -n kserve get sequence scoring-pipeline
   kubectl -n kserve get kafkasources,kafkasinks
   ```

2. Read active routing and compare it with the MLflow `champion` alias. If they differ, inspect the promoter logs for `model.promotion_rejected` and its reason. Check approval and validation, artifact integrity, Triton load and parity. The promoter writes `scoring-routing` after the gates pass.

   ```bash
   kubectl -n kserve get configmap scoring-routing -o jsonpath='{.data.routing\.json}'
   kubectl -n model-serving logs deploy/promoter --since=30m
   ```

3. Check Triton readiness for the routed model version using the commands below. A Ready Triton pod can have no ready model. For a Triton outage or inference errors, also check `kubectl -n model-serving logs deploy/triton --since=30m`. For feature errors, check `kubectl -n feature-registry get deploy feast-redis feast-stream` and confirm the registry and online feature materialization.
4. Identify affected applications by joining the incident's accepted submissions to their decision rows. Count missing decisions and rows with `scoring_unavailable` or `model_unavailable` reasons. Share the counts and incident window with credit operations. Use the [deadline reconciliation](decision-latency-burn.md#accepted-submission-reconciliation) to capture applications with no recorded outcome.

## Startup and delivery failures

An empty `scoring-routing` or unusable champion bundle makes `/readyz` return HTTP 503. Knative may have no ready scoring revision to receive events. For a request that reaches the handler, an unavailable model returns a `manual_review` decision with reason `model_unavailable`. It is unsafe to assume handler fallback is available through the deployed Sequence before a champion has loaded.

The Sequence step retries failed scoring delivery three times with exponential backoff starting at one second, then sends the event to `hc.scoring.dlq`. When the decision recorder consumes the dead letter, it records the `scoring_unavailable` manual-review fallback for an application without a decision. Check Sequence and KafkaSink readiness, DLQ lag and recorder health if an application is still pending. After recovery, reconcile pending applications and follow the [DLQ procedure](dlq-redrive.md) for any redrive. Preserve existing underwriter dispositions.

## Verify serving and the recorded outcome

For a rollback, use the [MLflow procedure](../architecture/model-serving.md#operator-runbook) to move `champion` back to the previous approved version. Confirm a successful promoter reconciliation and the expected `champion` in `scoring-routing`. Allow for ConfigMap volume propagation and scoring's polling interval. Verify readiness of the exact version, including on initial deployment:

```bash
kubectl -n model-serving port-forward svc/triton 18080:8000
```

In another terminal set `version` to the routed model version and run:

```bash
curl --fail --silent --show-error -o /dev/null \
  "http://127.0.0.1:18080/v2/models/credit_risk/versions/${version:?set the routed version}/ready"
```

Confirm the Knative Service is Ready. Use its traffic status to identify the serving revisions. Port-forward each serving scoring pod in turn to its container port 8080, then check that `/healthz` reports the expected `version` with `champion_loaded: true`. This verifies that the mounted route and bundle have reached the scoring replicas.

```bash
kubectl -n kserve port-forward "pod/${pod:?set the serving scoring pod}" 18081:8080
```

```bash
curl --fail --silent --show-error http://127.0.0.1:18081/healthz
```

Submit one new synthetic application eligible for scoring through the normal authenticated journey or the [test smoke](../03-handoff/test-env-runbook.md#e2e-checks). Save its public application ID. In the operational database, verify exactly one automated row bearing the expected version and the outcome shown to the user. Use the public ID from the current submission:

```sql
SELECT s.status, s.metadata->>'model_version' AS model_version, s.created_at
FROM loan_applications AS a
JOIN application_status_log AS s ON s.sk_id_curr = a.sk_id_curr
WHERE a.public_id = '<smoke application public ID>' AND s.automated_decision;
```

A fallback without that version does not verify serving. Confirm that the scoring fallback rate and scoring DLQ growth return to baseline.
