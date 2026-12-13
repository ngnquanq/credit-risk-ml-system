# Alert delivery failing or silent

**Notice.** `DriftReceiverDiscordFailing` (a post to the Discord alert channel failed in the last 15 minutes) or `AlertPathSilent` (no Watchdog heartbeat reached the drift receiver for two hours). Also: the "Alert path alive" message, posted every 6 hours, stopped appearing in the channel.

**What already happens.** When a post fails the receiver answers 503 and Alertmanager retries with its own backoff, so a short outage loses nothing; the channel can see the same alert twice. The Airflow retraining bridge is idempotent and is not blocked by Discord. The heartbeat is the always-firing `AlertPathHeartbeat` alert (our own, not the stack's `Watchdog`, which carries no namespace label and so is not routed on the lab): Alertmanager repeats it hourly, the receiver posts one message to the channel every 6 hours and exports `drift_receiver_watchdog_last_seen_timestamp_seconds`.

**Do.**
1. `kubectl -n monitoring logs deploy/drift-receiver --since=30m | grep discord_delivery`: read the `status` of each post. `429` is a rate limit, `URLError` or `TimeoutError` is the network, `401` or `404` is a revoked or deleted webhook.
2. For a revoked or deleted webhook, follow [Rotate the Discord webhook](#rotate-the-discord-webhook).
3. No `discord_delivery` lines and no `alert_routed` lines: the problem is upstream. Check `kubectl -n monitoring get pods` for Alertmanager and the receiver, and the Alertmanager logs for notify errors. `AlertPathHeartbeat` should be firing in Prometheus.
4. Receiver pod not ready or restarting: `kubectl -n monitoring describe pod -l app=drift-receiver`. Its restart resets the heartbeat clock to the pod start time.

After provisioning or rotating the webhook, check `drift_receiver_discord_configured` in Prometheus: `1` means a webhook with a valid Discord prefix is set, `0` means it is missing or malformed. It does not prove the webhook works; the "Alert path alive" message does. No alert watches this gauge, because an alert about a missing webhook would travel the same missing path.

**Confirm.** The channel shows an "Alert path alive" message and `drift_receiver_discord_deliveries_total{status="204"}` increases.

**Limit.** Both alerts travel the path they watch. A silent channel is the signal; there is no second channel yet.

**Do not** paste the webhook URL into tickets or chat; anyone holding it can post to the channel.

## Rotate the Discord webhook

1. Create a new webhook in the Discord channel settings under Integrations, Webhooks. For `eks-oss` and `aws-managed`, update the JSON entry `crs/monitoring/drift-discord` in AWS Secrets Manager with the new `url` and the optional `mention`. In the local lab, set `DISCORD_WEBHOOK_URL` in your environment and run `make k8s-discord-webhook`.
2. On the ESO targets, wait for the hourly refresh or trigger one with `kubectl -n monitoring annotate externalsecret drift-discord force-sync="$(date +%s)" --overwrite`. Run `kubectl -n monitoring describe externalsecret drift-discord` and confirm `Ready=True` and a refresh time after the store update.
3. On the ESO targets, run `kubectl -n monitoring rollout restart deployment/drift-receiver` and `kubectl -n monitoring rollout status deployment/drift-receiver` so the pods load the new Secret values.
4. After the rollout, confirm the channel receives the next `AlertPathHeartbeat` as an “Alert path alive” message and that `drift_receiver_discord_deliveries_total{status="204"}` records a successful delivery from the restarted receiver.

## Runbook links in alerts

Alert rules carry the canonical runbook URL (repository `master`). The drift receiver rewrites it when `RUNBOOK_BASE_URL` is set on its Deployment, for example `https://github.com/<owner>/<repo>/blob/<release-tag>/`, so an environment that runs a tagged release sends operators to the runbooks of that release. Only links that start with the canonical prefix are rewritten. The Alertmanager and Grafana UIs still show the canonical URL, because they read the rule annotation directly.
