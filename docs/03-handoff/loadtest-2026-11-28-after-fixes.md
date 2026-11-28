# Full-flow load test after the bottleneck fixes, 2026-11-28

> Follow-up: [150 applications/s, capacity changes and a final profile up to 200/s](loadtest-2026-11-29-150.md).

## Outcome

The platform now sustains **100 applications/s** through the authenticated API, twice the baseline ([2026-11-27](loadtest-2026-11-27-full-flow.md), stable at 50/s). At 100/s over 10 minutes the first-decision p50/p95/max was 3.17/3.86/4.85 s and did not change between the first and last third of the step (3.18 s both). The baseline needed 319.69/510.20 s at the same rate. ClickHouse peaked at 1.24 of its 4 cores (baseline: pinned at 4.0), and every consumer lag stayed below 260 messages apart from one Knative group that sits at a constant floor.

**150/s is not sustainable and the first limit is the API itself.** Both API pods (2 replicas, 0.5 CPU limit each) were CPU-throttled, the liveness probe killed one of them (exit 137) and the generator saw `ConnectionRefusedError` on 7.5 % of the last 3,000 requests, which tripped the 5 % error guard after 70 s. Downstream was not the limit at 150/s: ClickHouse 1.33 cores, decision latency of the accepted applications still 3.57 s p50.

The fixes in `312ae57` did what they were meant to do:

| Fix | Evidence |
|---|---|
| Sort keys | Point lookups read 0 rows and take 1 to 3 ms on average (baseline: 0.75 to 1.15 s, 1.7 million rows). |
| One record per application | One lookup per application and table: 96,6xx to 96,7xx lookups per table for 97,500 applications; CDC records per application 0.985 to 1.004. |
| Edge-triggered readiness | Exactly one `hc.feature_ready` per decided application, zero duplicates (baseline 1.88 events per application). |
| One automated decision | Rows per application 1.00 in every step; no duplicate rows. |
| No silent loss | All 186 applications that never got features emitted exactly one `hc.feature_timeout` (baseline: 3 lost silently). |

**Two new defects surfaced and are the next fixes** (details below): ClickHouse background merges of `system.query_log` push the server past its 3.6 GiB memory limit, so a lookup fails with code 241 and the consumer sends it to the DLQ as non-transient (0.19 % of applications), and the decision recorder cannot record a readiness timeout (`KeyError: 'event_id'`), so those applications end in `hc.decisions.dlq` instead of `manual_review`.

This is a capacity result for one shared lab host, not a production SLA.

## Setup

What changed since the baseline: commit `312ae57` (sort keys on all tables and marts, no API dual write, query consumers process only Debezium create/snapshot records with manual commit, outage pause and replay and `hc.enrichment.dlq`, E3 readiness coordinator with sweeper, migration 007 one automated decision per application). Everything else is as in the baseline: same host (24 CPUs, about 31 GiB, RTX 3060), single-node Minikube `mlops`, API 2 / bureau consumer 2 / feature consumer 2 / Flink task managers 2 / Feast stream 2 / scoring 2 / decision recorder 2 / Triton 1 (GPU, champion v1 plus shadow challenger v2), same open-loop generator (in-cluster Python pod, 500 workers, token refreshed every 2 minutes through a Secret), same monitor (30 s samples, searxng bystander probe), same one reused set of three documents.

Differences in this run, all recorded in `~/crs-logs/lt2/version.txt` on the lab:

- The lab host rebooted before the run. Minikube was restarted. **Redis has no persistence** (`appendonly no`), so the Feast online store and the readiness keys were empty afterwards. **The Flink jobs were not recovered** (no HA, no checkpoints), so both were resubmitted once with `FLINK_SCAN_STARTUP_MODE=latest-offset` (job ids `a3489d92315097938f2dcfff2e9da6f2` and `94aacee0914b9ef0d88876558d41092f`); the topic end offsets did not move, so there was no replay. State from before the reboot (Redis features of earlier applications) is gone. This does not affect the test, which submits new applications.
- The Flink jobs now read `FLINK_SCAN_STARTUP_MODE` (default `earliest-offset`, only `earliest-offset` and `latest-offset` allowed) so a resubmit without checkpoints does not replay the whole CDC topic. Checkpointing plus group offsets is Phase 2.
- The dbt marts were rebuilt with `ORDER BY SK_ID_CURR` (all 6 marts verified in `system.tables.sorting_key`, row counts unchanged); `mart_bureau_features` needed `assumeNotNull(SK_ID_CURR)` because a Nullable column cannot be a sorting key (the source has 0 NULL keys).
- Debezium Connect was OOM-killed at about 50/s in the first attempt (below) and its heap was capped, see "Aborted first attempt".
- Images built into the Minikube daemon (never pushed): `ngnquanq/credit-risk-api:dev`, `ngnquanq/credit-risk-consumers:dev` (also the decision recorder), `ngnquanq/feast-repo:v18`, `flink-pyflink:dev`, `dbt-clickhouse:dev`; digests in `version.txt`.

## Functional checks before load

| Check | Evidence |
|---|---|
| Migration 007 | Column `automated_decision` and index `uq_status_log_one_automated_decision` present (46 rows kept). |
| Smoke submit (`api_flow.py`, 29 of 29 checks) | One application: `hc.feature_ready` +1, `hc.scoring` +1, exactly one status row (`approved`, `automated_decision = true`). |
| No `APPLICATION_SUBMITTED` on the CDC topic | The two new records for the smoke application are Debezium `c` and `u` (the `u` is the document attach). No API-written record. |
| Duplicate readiness | One source record (`hc.application_dwh`, key 981783610) re-produced for an already-ready application: `hc.application_dwh` +1, `hc.feature_ready` unchanged. |
| Poison record | One non-JSON record on the CDC topic landed in `hc.enrichment.dlq` once per consumer group (2 records) with headers `error`, `error_class=JSONDecodeError`, `attempts`, `source_topic`, `source_partition`, `source_offset`, `consumer_group`, `failed_at`. `scripts/ops/replay_dlq.py` dry run (inside a consumer pod) counted `matched: 2`; not replayed. |
| Outage pause | ClickHouse scaled to 0 for 60 s while submitting 1/s (90 applications). Both consumers logged `enrichment_paused` with growing pause (1, 2, 4 s ...), nothing went to the DLQ, all 90 applications were decided afterwards, 1 row each. |
| Topics | `hc.enrichment.dlq` created (4 partitions) after re-applying the `shared-topics` ConfigMap and re-running the topic job. |

## Per-step results

API latency is send-to-response measured from the scheduled time. Decision latency is from the HTTP 201 response to the first decision row. The three steps ran back to back (50/s 5 min, 75/s 5 min, 100/s 10 min), then 150/s separately after the system had drained.

| Rate | Hold | Submitted / HTTP 201 | Error rate | API p50 / p95 / p99 | First decision p50 / p95 / max | Decided (at least one row) | Rows per app | First-third vs last-third p50 | Result |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 50/s | 5 min | 15,000 / 15,000 | 0% | 8 / 11 / 16 ms | 2.96 / 3.61 / 4.39 s | 14,978 (99.85%) | 1.00 | 2.98 / 3.00 s | stable |
| 75/s | 5 min | 22,500 / 22,500 | 0% | 8 / 12 / 20 ms | 3.05 / 3.71 / 4.40 s | 22,466 (99.85%) | 1.00 | 3.04 / 3.09 s | stable |
| 100/s | 10 min | 60,000 / 60,000 | 0% | 8 / 17 / 44 ms | 3.17 / 3.86 / 4.85 s | 59,899 (99.83%) | 1.00 | 3.18 / 3.18 s | stable |
| 150/s | stopped at 70 s | 10,500 / 10,274 | 2.2% (7.5% in the last window) | 1,888 / 6,530 / 11,857 ms | 3.57 / 4.48 / 5.45 s | 10,258 (99.84%) | 1.00 | 3.61 / 3.50 s | API saturated, guard stop |

The 150/s errors were all `ConnectionRefusedError` (226), the first at +59 s. Undecided applications are covered under "Completeness".

### Lag and resources

Consumer lag, start -> end of the step (max). `hc.feature_ready` source is the `knative-scoring-consumer` group, which sits at a floor of 250 to 600 that does not grow within a step.

| Rate | Bureau lag | Feature-consumer lag | `hc.feature_ready` source lag max | Knative channel lag max | Decision-recorder lag max |
|---:|---:|---:|---:|---:|---:|
| 50/s | 0 -> 1 (26) | 15 -> 1 (35) | 286 | 59 | 4 |
| 75/s | 20 -> 19 (64) | 38 -> 38 (39) | 411 | 60 | 11 |
| 100/s | 51 -> 27 (77) | 51 -> 24 (80) | 611 | 105 | 2 |
| 150/s | not above 100 | not above 100 | 600 | 715 | not above 100 |

| Rate | ClickHouse peak CPU / memory | Node CPU / memory peak | Host available RAM min | GPU peak | Bystander probe max |
|---:|---:|---:|---:|---:|---:|
| 50/s | 653m / 1.35 GiB | 3.5 cores (14%) / 59% | 8,636 MiB | 73% | 3 ms |
| 75/s | 955m / 1.65 GiB | 4.9 cores (20%) / 60% | 8,591 MiB | 75% | 3 ms |
| 100/s | 1,238m / 1.87 GiB | 6.2 cores (25%) / 62% | 8,198 MiB | 75% | 3 ms |
| 150/s | 1,332m / 2.0 GiB | 5.8 cores (24%) / 61% | 7,934 MiB | 72% | 3 ms |

Other peaks at 100/s: API 327m per pod (of 500m), bureau consumer 86m, feature consumer 137m, decision recorder 144m, Triton 960m (1 core), Postgres 506m, Kafka broker 400m and 1.8 GiB (of 2.5 GiB; 1.9 GiB at 150/s), scoring 248m, Debezium 15m and 0.5 GiB after the heap cap. Flink back pressure `ok`, maximum ratio 0.0 (checkpoint counts are zero: none enabled). No pod restarted during the three steps; at 150/s one API pod restarted (liveness, exit 137, `nr_throttled` 1,015 of 17,967 periods on the other). Drain after the 100/s step ended: every lag was 0 within 24 s (baseline about 9 minutes), last decision 4.9 s after the stop.

ClickHouse lookups during the run (`system.query_log`, 97,500 applications): `bureau` 1.1 ms average / 2 ms p99, `external_score` 0.1 ms, `mart_credit_card_balance` 1.6 ms, `mart_pos_cash_balance` 1.2 ms, `mart_previous_application` 2.9 ms / 7 ms p99; every query read 0 rows. Before the migration: `bureau` 26 ms and 686,831 rows, `bureau_balance` 6 ms and 9,099,975 rows, `mart_application` 5 ms and 146,194 rows; after the sort keys: `bureau` 17 ms and 16,384 rows (granule-sized read, cold cache), `bureau_balance` 1 ms and 2,731 rows, `mart_application` 1 ms and 8,192 rows.

## Before and after

| Metric | Before (2026-11-27) | After |
|---|---:|---:|
| Max stable rate | 50/s | 100/s (150/s fails at the API) |
| First decision p50 / p95 at 50/s | 3.00 / 4.29 s | 2.96 / 3.61 s |
| First decision p50 / p95 at 75/s | 82.00 / 122.90 s (saturated) | 3.05 / 3.71 s |
| First decision p50 / p95 at 100/s | 319.69 / 510.20 s (saturated) | 3.17 / 3.86 s |
| First-third vs last-third p50 at 100/s | 106.96 / 504.42 s | 3.18 / 3.18 s |
| API p50 / p95 / p99 at 100/s (from schedule) | 9.6 / 119.8 / 910.7 ms | 8 / 17 / 44 ms |
| ClickHouse peak CPU at 100/s | 4,000m (limit) | 1,238m |
| Lookup duration and rows read | 0.75 to 1.15 s, 1.7 million rows | 1 to 3 ms, 0 rows |
| Bureau / feature lag end of 100/s step | 46,745 / 60,945 | 27 / 24 |
| Drain after the last step | about 9 min | 24 s |
| Readiness events per decided application | 1.88 | 1.00 (0 duplicates) |
| Decision rows per application | 1.00 to 2.0 (duplicates) | 1.00 |
| Applications never decided | 3 of 108,000, silent | 186 of 120,824 (0.15%), each with one `hc.feature_timeout` |
| Lookups per application | 2 (CDC row plus `APPLICATION_SUBMITTED`) | 1 |

## Completeness: what is left undecided

Of 97,500 + 10,274 + 13,050 (aborted first attempt) accepted applications, 186 never reached 3/3 sources: 157 at 50 to 100/s, 16 at 150/s, 13 in the first attempt. All 186 produced exactly one `hc.feature_timeout` (after the 900 s hard timeout) and none produced a duplicate readiness event.

- **Cause:** `hc.enrichment.dlq` holds 189 records: 187 `DatabaseError` plus the 2 poison records of the functional check. Each `DatabaseError` is a ClickHouse HTTP 500 with `Code: 241 MEMORY_LIMIT_EXCEEDED` (server limit 3.6 GiB, 90 % of the 4 GiB container). The stack in the ClickHouse log is a background `MergeTask` on partition `202611` of a system log table (`202611_1_3128_293`): the 300 queries/s of the run make `system.query_log` merge large wide parts, `MemoryTracking` jumps to 3 GiB and a concurrent lookup is the one that gets refused. The queries themselves use under 1 MiB.
- **Consumer behaviour:** `clickhouse_connect` raises `DatabaseError` for this, which is not in `TRANSIENT_LOOKUP_ERRORS` (`OperationalError` and connection errors only), so the record is dead-lettered after one attempt instead of pausing and replaying like an outage. The DLQ did its job (nothing lost silently, `replay_dlq.py` dry run matches 189), but replay has to be run by hand.
- **Recorder bug found by the run:** `hc.feature_timeout` payloads carry `sk_id_curr`, `missing_groups` and `first_seen_ts` but no `event_id`, and `DecisionRecorder.handle_timeout` read `event["event_id"]`. Every timeout therefore raised `KeyError: 'event_id'` and landed in `hc.decisions.dlq` (186 records) instead of becoming a `manual_review` row. Fixed in the repo (derived id `timeout:<sk_id_curr>`, unit test added) but **not redeployed**: the measured numbers above are from the deployed recorder, so those 186 applications have no decision row.

## Aborted first attempt

The first 50/s step was stopped by the OOM guard after 260 s (13,050 applications): `debezium-connect` was OOM-killed (exit code OOMKilled, 1 GiB limit). The Debezium image defaults to `-Xmx2G`, above its container limit, so the JVM grew until the kernel killed it. Repo fix in `platform/foundation/integration/cdc/01-debezium.yaml`: `KAFKA_HEAP_OPTS=-Xms256M -Xmx1G` and limit 1.5 GiB. The connector resumed from its committed LSN, nothing was lost, and the three steps above ran on the corrected pod (0.45 to 0.6 GiB RSS, no restart). These 13,050 applications (13,037 decided, 13 timed out) are not in the tables above. A ClickHouse restart for the outage check just before it had left a burst of merge work, which is where the first code 241 errors came from; they continued during the main run (above).

## Bottleneck diagnosis and next fixes

First saturating component, in order of rate: at 150/s **the API tier** (2 pods x 0.5 CPU, throttled, liveness failure, connection refused). Nothing downstream saturated up to 150/s: ClickHouse 1.33 of 4 cores, bureau and feature consumers 0.1 to 0.15 of 2 cores each, Triton 0.92 cores and 72 % GPU, Kafka broker 1.9 of 2.5 GiB, node CPU 24 %, memory 62 %, Flink back pressure `ok`.

Next fixes, in order:

1. API: raise the CPU limit (0.5 -> 1) or add replicas (HPA on CPU), and relax the liveness probe so a busy pod is not killed. Re-run 150 and 200/s.
2. ClickHouse: stop `system.query_log` from competing with lookups (set `log_queries = 0` for the consumer profile, or a short TTL and `query_log` merge settings) and treat `MEMORY_LIMIT_EXCEEDED` (241) and too-many-queries (202) as transient in the consumers so they pause and replay instead of dead-lettering. Until then, run `scripts/ops/replay_dlq.py` after a load.
3. Redeploy the decision recorder with the timeout fix and re-run the DLQ of 186 timeouts through it, so every application ends with exactly one decision.
4. Enable Flink checkpointing and group-offset start (Phase 2) and Redis persistence (AOF or RDB on a volume): a node reboot currently wipes the Feast online store, the readiness keys and the Flink jobs, which then need a manual resubmit.
5. Before going beyond 150/s: Kafka broker memory (1.9 of 2.5 GiB at 150/s), Postgres (0.6 cores), and the Knative channel (lag 715 at 150/s, the first downstream queue to grow).
6. Autoscale the query consumers on Kafka lag, not pod CPU (unchanged from the baseline; not needed up to 150/s now that lookups take 1 ms).

## Left as is

- `api-gateway/audit-verify` CronJob fails with `secret "audit-secrets" not found` (pre-existing, not part of this change).
- The API deployment keeps the lab `hostAliases` and `auth-ca` patch added by `scripts/lab/api_flow_identity.sh up`; `down` only turns the password grant off and removes the token, as last time.

## Drain, disk, cleanup

- Before the run the host filesystem was 82 % used (355 GB used, 79 GB free; Kafka 5.3 GB; Postgres 53 MB with 118 applications; Redis 91 keys). After the runs it was 83 % (359 GB, 75 GB free; Kafka 7.8 GB). After the cleanup 84 % (360 GB used, 74 GB free; Kafka 9.0 GB, which retention (`retention.bytes` 512 MiB per partition) clears by itself).
- Cleanup, in the new order: bureau and feature consumers scaled to 0, then 120,915 test applications, identities and 120,729 status rows (all created in this session, `created_at` window 05:38 to 06:25 UTC, covering the functional checks, the 1/s outage test, the aborted attempt and the three runs) deleted from `ops-postgres` (back to 27 applications, 27 identities, 46 status rows; 8.6 MB after `VACUUM FULL`), then Redis emptied (all 120,915 keys were from this session: the reboot had left it at 0 keys; `FLUSHDB` replaced the key scan because the binary Feast keys do not survive `xargs`), then the consumers scaled back to 2. The consumers skipped the delete records and caught up in under 90 s with no DLQ growth and no new decision rows (baseline: about 12 minutes and 2 GB of Kafka).
- Left in place: Kafka topics (retention), 189 `hc.enrichment.dlq`, 186 `hc.feature_timeout` and 186 `hc.decisions.dlq` records (test data, retention), ClickHouse `system.query_log`, and the small number of test documents in MinIO (one reused set of three plus one per smoke run).
- The test identity grant was turned off (`api_flow_identity.sh down`), the token file and the token Secret removed, the generator pod, ConfigMaps and port-forwards removed.

Raw evidence stays on the lab under `~/crs-logs/lt2/` (mode 600): request JSONL and decision mappings per run (`a/`, `b/`, `c/`, `outage/`), 30-second monitor samples (`monitor-*.jsonl`), topic offsets (`tops-*.jsonl`), readiness events (`feature_ready_all.txt`), ClickHouse before/after timings, DLQ records, build logs. No secret value is present in this report.
