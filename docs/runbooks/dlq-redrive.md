# Re-drive a dead-letter queue

**Notice.** Alert `DeadLetterTopicGrowing` (a `hc.*.dlq` end offset grew) or `FeatureReadinessTimeouts` (`hc.feature_timeout` grew), or a DLQ has messages after an incident. The alerts come from `platform/foundation/observability/monitoring/rules/` and need the Kafka exporter: `make k8s-monitoring k8s-kafka-exporter k8s-alert-rules`.

Every DLQ record carries the headers `error`, `error_class`, `source_topic`, `source_partition`, `source_offset`, `consumer_group`, `failed_at` (and the trace headers). The enrichment DLQ adds `attempts`.

**Inspect and re-drive with one script.** `scripts/ops/replay_dlq.py` is a dry run unless `--apply`. It prints counts (`scanned`, `matched`, `replayed`, `invalid_destination`, `by_error_class`) and republishes only to a topic named in `contracts/topics/topics.env`.

```bash
python scripts/ops/replay_dlq.py --dlq decisions --error-class ValueError            # count only
python scripts/ops/replay_dlq.py --dlq decisions --sk-id 100002 --apply               # re-drive one application
python scripts/ops/replay_dlq.py --dlq enrichment --start 2026-11-28T00:00:00Z --apply
```

Filters: `--error-class`, `--sk-id`, `--start` (inclusive), `--end` (exclusive). `KAFKA_BOOTSTRAP_SERVERS` selects the broker.

**`hc.enrichment.dlq`.** Fix the cause (ClickHouse, bureau service), then `--dlq enrichment`. Records go back to the CDC topic only.

**`hc.scoring.dlq`.** Usually nothing to do: each message already produced a `manual_review` row. A later score never overrides it (see below). `scripts/ops/replay_dlq.py` does not support this topic (`--dlq` takes `enrichment` or `decisions`). Find the applications still `submitted` (none should be) with this query and resubmit them through the normal intake path, not by replaying the topic:

```sql
SELECT la.sk_id_curr FROM loan_applications la
LEFT JOIN application_status_log s ON s.sk_id_curr = la.sk_id_curr
WHERE s.id IS NULL AND la.created_at > '<incident start>';
```

**`hc.decisions.dlq`.** Events the recorder could not parse (bad status, missing field, malformed JSON). `source_topic` says where each came from (`hc.scoring`, `hc.feature_timeout` or `hc.scoring.dlq`).
1. Read the headers: `kafka-console-consumer --topic hc.decisions.dlq --from-beginning --max-messages 5 --property print.headers=true`, or the dry run above (`by_error_class`).
2. Fix the producer (scoring service event shape) first. Re-driving an unfixed record only sends it back to the DLQ.
3. Only after the bounded steps in "Order of work" below have passed (dry run, one record, then the window), run `python scripts/ops/replay_dlq.py --dlq decisions --start <incident start> --end <incident end> --apply`. It republishes each record to its `source_topic` and partition. Records whose `source_topic` is not a decision-path topic are counted as `invalid_destination` and never sent.

**What a re-driven score does.** The recorder is idempotent on `event_id`, and an application keeps its first automated decision. If that decision is `manual_review` (policy band, readiness timeout or scoring dead letter), the re-driven score does not change the status: it is stored as a non-automated `manual_review` row with the score and `reasons = ["score_attached"]` for the reviewer, and the recorder logs `decision_score_attached_total`. If the first decision was `approved` or `rejected`, the re-driven score is dropped and logged as `decision_already_decided_total`.

**Order of work.** Never start with a broad apply.
1. Dry run for the incident window (`--start`, `--end`) and read `by_error_class`. Stop here if `invalid_destination` is not zero.
2. Re-drive one record: add `--sk-id <id> --apply` for one application whose cause is fixed, and confirm its decision row appears and no new record reaches the DLQ.
3. Only then apply the window, and watch the DLQ end offset for at least 15 minutes (the `DeadLetterTopicGrowing` rule must stay quiet).

**Malformed payloads that cannot be fixed.** A record that fails again after the producer fix is kept in the DLQ and not re-driven. Record its `source_topic`, `source_partition` and `source_offset` in the incident ticket, and escalate to the owner of the producer (scoring for `hc.scoring`, the recorder for `hc.decisions.dlq`). Do not edit or delete records to make the alert resolve.

**Supported actions per DLQ.**

| DLQ | Supported action | Escalate when |
|---|---|---|
| `hc.enrichment.dlq` | Re-drive to the CDC topic after ClickHouse or the bureau service is fixed | The same `error_class` returns after a fix |
| `hc.scoring.dlq` | Reconcile with the SQL above, re-drive only applications still `submitted` | Any application has no status after the incident window |
| `hc.decisions.dlq` | Re-drive to `source_topic` after the producer fix | A malformed payload persists |

**Confirm.** Records stay in a DLQ topic after a re-drive (the tool republishes, it does not delete), so an empty topic is never the criterion. Recovery means: every application from the incident window has a terminal status or sits in the review queue (the SQL above returns no rows), the DLQ end offset has not grown for the 15-minute observation window, and `DeadLetterTopicGrowing` has resolved. Records you left in place are listed in the incident ticket with their `source_topic`, `source_partition` and `source_offset`.
