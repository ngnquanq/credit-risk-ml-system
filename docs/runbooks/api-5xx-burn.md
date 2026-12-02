# API 5xx burn rate

**Notice.** `SloApiAvailabilityBurnFast` (page) or `SloApiAvailabilityBurnSlow` (ticket). Applicants see errors on submission. Metric: `crs_api_http_requests_total{route="applications_submit",code=~"5.."}` (emitted by loan-api, see [SLOs](slo.md)). Split the 5xx by `code`: 503 means a dependency answered badly (the API log line `Dependency unavailable` names the error class: database pool, too many clients, storage, key service), 500 is a bug (the log has the stack, find it by the `trace_id` in the access line). Also use the portal probe, ingress logs and pod restarts.

**What already happens.** Failed submissions are not scored and no one is approved. The portal shows the error and the applicant can retry.

**Do.**
1. `kubectl -n api-gateway get pods` and `kubectl -n api-gateway logs deploy/api-service --tail=200`. Look for `OOMKilled`, probe restarts, `ConnectionRefused`.
2. If pods are CPU-throttled (`kubectl top pods`), scale up: `kubectl -n api-gateway scale deploy/api-service --replicas=4`. The 150/s load test showed throttling as the first limit.
3. If errors come from the database, follow [database failover](db-failover.md). If from sign-in, [Keycloak down](keycloak-down.md).
4. If a release just rolled out, `kubectl -n api-gateway rollout undo deploy/api-service`.

**Confirm.** The 5m error ratio is back under the budget and the portal probe passes.

**Do not** restart the consumers or the Flink jobs for an API-only incident.
