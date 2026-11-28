# Full-flow load test, 2026-11-27

Re-run after the bottleneck fixes (stable at 100/s, ClickHouse no longer first): [Full-flow load test after the fixes, 2026-11-28](loadtest-2026-11-28-after-fixes.md).

## Outcome

The highest tested stable rate was **50 requests/s** through the authenticated self-service API. A 5-minute diagnostic at 75 requests/s and the 10-minute 100 requests/s step both accumulated upstream consumer lag and rising submit-to-decision delay. The first hard resource ceiling was ClickHouse at its 4-core container limit, feeding the bureau and feature query consumers. Its tables have no sorting key (`ORDER BY tuple()`), so every point lookup by `SK_ID_CURR` scans the whole table.

The main ramp accepted all 85,500 submissions with HTTP 201 and no terminal client errors. At 50 requests/s the first-decision p50/p95 was 3.00/4.29 seconds and did not worsen across the step. At 100 requests/s it was 319.69/510.20 seconds; p50 rose from 106.96 seconds in the first third to 504.42 seconds in the last third.

This is a capacity result for one shared lab host, not a production SLA. The main run also exposed an amplification defect: 85,500 applications produced 160,885 matched `hc.feature_ready` and decision events (1.88 events per application) because readiness is emitted again when a duplicate source update arrives after the coordination set has already reached 3/3.

## Setup

| Item | Configuration |
|---|---|
| Host | 24 logical CPUs, about 31 GiB RAM, NVIDIA GeForce RTX 3060 12 GiB; personal services remained running |
| Cluster | Single-node Minikube `mlops`, Kubernetes v1.28.3, Calico, NVIDIA device plugin |
| API path | Keycloak applicant token -> `POST /api/v1/applications` -> PostgreSQL -> Debezium -> Kafka -> query consumers and Flink -> Feast/Redis -> `hc.feature_ready` -> Knative/scoring -> Triton -> `hc.scoring` -> decision recorder -> PostgreSQL |
| Serving | Triton FIL `crs/tritonserver-fil:26.10`, one GPU replica, champion version 1 plus shadow challenger version 2 |
| Replicas during measured steps | API 2, bureau consumer 2, feature consumer 2, Flink task manager 2, Feast stream 2, scoring 2, decision recorder 2, Triton 1 |
| Autoscaling | Bureau and feature consumer HPAs: min 2, max 6, 70% CPU. Four Kafka partitions cap useful consumer parallelism at four. The HPAs scaled during the post-run drain, not during the measured steps. |
| Key resource limits | ClickHouse 4 CPU; Triton 4 CPU / 4 GiB / 1 GPU; each query consumer 2 CPU / 1 GiB; each scoring container 2 CPU / 1 GiB |
| Generator | In-cluster Python standard-library pod, 500 workers, fixed-clock open-loop arrivals. Generator CPU peaked at 48 millicores. A host-side driver refreshed the short-lived token and watched error guards. |
| Documents | One test-only set of three ownership-validated documents was uploaded once and reused for all self-service submissions. The test measures application submission, not repeated object upload throughput. |
| Monitoring | 30-second samples: consumer-group lag, pod/node CPU and memory, GPU, restarts, OOM/eviction, Flink REST backpressure/checkpoints, and a bystander searxng latency probe |

The request generator recorded latency from both the scheduled arrival and the actual socket send. They were effectively identical, including at 100 requests/s, so generator scheduling did not hide platform delay.

## Ramp results

API latency below is send-to-response. Decision latency is from the HTTP 201 response to the first final row written by the decision recorder. A matched `hc.feature_ready` event proves that all three source groups reached Feast coordination.

| Rate | Hold | Submitted / HTTP 201 | Error rate | API p50 / p95 / p99 | First decision p50 / p95 / max | Unique decided at first capture | First-third vs last-third p50 | Result |
|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 10/s | 5 min | 3,000 / 3,000 | 0% | 8.4 / 10.5 / 13.4 ms | 2.51 / 3.37 / 3.93 s | 3,000 | 2.54 / 2.53 s | stable |
| 25/s | 5 min | 7,500 / 7,500 | 0% | 8.3 / 11.6 / 14.9 ms | 2.63 / 3.41 / 3.97 s | 7,500 | 2.61 / 2.64 s | stable |
| 50/s | 5 min | 15,000 / 15,000 | 0% | 9.1 / 16.7 / 26.8 ms | 3.00 / 4.29 / 7.45 s | 14,999 | 2.92 / 2.97 s | stable; one application never decided (see below) |
| 100/s | 10 min | 60,000 / 60,000 | 0% | 9.6 / 119.8 / 910.7 ms | 319.69 / 510.20 / 515.22 s | 60,000 | 106.96 / 504.42 s | saturated |
| 75/s diagnostic | 5 min | 22,500 / 22,500 | 0% | 9.1 / 26.7 / 53.4 ms | 82.00 / 122.90 / 127.28 s | 22,498 | 31.74 / 116.47 s | saturated |

The diagnostic was run after the main ramp to narrow the ceiling. It is not mixed into the 85,500-request main total.

## Lag and resource time series

The values below use non-overlapping step windows. Small lags at 10-50 requests/s oscillated around a bounded level; they did not show the linear growth seen at 75 and 100 requests/s.

| Rate | Bureau lag start -> end (max) | Feature-consumer lag start -> end (max) | `hc.feature_ready` source lag max | Knative channel lag max | Decision-recorder lag max |
|---:|---:|---:|---:|---:|---:|
| 10/s | 42 -> 41 (50) | 54 -> 54 (54) | 67 | 28 | 1 |
| 25/s | 100 -> 107 (117) | 123 -> 128 (144) | 176 | 80 | 0 |
| 50/s | 208 -> 252 (390) | 245 -> 309 (389) | 470 | 182 | 2 |
| 75/s | 552 -> 6,469 (6,469) | 1,933 -> 15,286 (15,286) | 600 | 375 | 8 |
| 100/s | 1,535 -> 46,745 (46,745) | 2,335 -> 60,945 (60,945) | 798 | 397 | 829 |

At 100 requests/s, bureau lag grew by roughly 4,500 messages/minute and feature-consumer lag by roughly 5,900 messages/minute during the hold. The main generator stopped at 21:52:51+07:00; all main-run lags reached zero by 22:02:05, about 9 minutes later (the last decision row came 505 s after the stop).

| Rate | ClickHouse peak CPU | Node CPU / memory peak | Host available RAM minimum | GPU peak | Bystander probe max |
|---:|---:|---:|---:|---:|---:|
| 10/s | 462m | 6% / 61% | 10,865 MiB | 14% | 3 ms |
| 25/s | 1,107m | 13% / 62% | 10,631 MiB | 17% | 3 ms |
| 50/s | 2,905m | 30% / 64% | 9,980 MiB | 40% | 5 ms |
| 75/s | 4,000m | 38% / 66% | 9,231 MiB | 72% | 4 ms |
| 100/s | 4,000m | 38% / 65% | 9,392 MiB | 68% | 6 ms |

No pod restarted during either measured run, and no pod was OOMKilled or evicted. No memory guard crossed 90%; the bystander service did not degrade. Flink reported `ok` backpressure with a maximum ratio of 0.0. Checkpoint counts were zero, so checkpoint duration and failure rate are not measurable in this deployment.

## Coordination and delivery

| Main-run rate | Unique applications with 3/3 readiness | Readiness/decision events | Applications with duplicate readiness |
|---:|---:|---:|---:|
| 10/s | 3,000 | 4,254 | 1,067 |
| 25/s | 7,500 | 11,158 | 3,287 |
| 50/s | 14,999 | 25,137 | 8,722 |
| 100/s | 60,000 | 120,336 | 59,979 |

`hc.feature_timeout` and `hc.scoring.dlq` both had zero end offsets in the first post-run check. Every matched readiness event had a matched decision row, so there was no observed loss between readiness and the decision recorder. Final post-drain reconciliation is recorded below.

## Bottleneck diagnosis

The first saturating component is the ClickHouse-backed bureau/feature query stage:

- At 75 and 100 requests/s, ClickHouse was pinned at its 4,000 millicore limit while bureau and feature consumer lag grew continuously.
- The node was only 38% CPU and at most 66% memory, so this was a container/service ceiling rather than whole-host exhaustion.
- Flink had no backpressure. Feast application lag, Knative channel lag, and decision-recorder lag remained small relative to the upstream query-consumer backlog during the measured holds.
- Triton peaked below one CPU core in the main ramp and at 68% GPU utilization; serving was not the first limit.
- The query-consumer HPAs key off consumer CPU. The consumers spent time waiting on the capped ClickHouse service, so they did not scale during the ramp; delayed scaling during drain could not prevent backlog formation.

The readiness amplification defect increases downstream work after the first bottleneck. Redis coordination stores a set of the three source names, but once its cardinality is three, every duplicate source update returns three and emits readiness again. At 100 requests/s this almost exactly doubled scoring and decision events.

## Recommended fixes

In order of expected gain. Evidence for each is in the sections above and below.

1. Give every table in `application_external` and `application_mart` the sorting key `ORDER BY (SK_ID_CURR)` (`platform/analytics/data-warehouse/02-clickhouse-init.yaml` and the dbt models), rebuild them, and re-run 50/75/100 requests/s. Do this before raising the ClickHouse CPU limit.
2. Do one lookup per application. The query consumers receive two records per application on `hc.applications.public.loan_applications` (the CDC row and the `APPLICATION_SUBMITTED` event) and look up both; ignore one kind or cache per `SK_ID_CURR`.
3. Make readiness edge-triggered. In the coordination Lua script, atomically set a `ready_emitted` marker and return true only on the first 3/3 transition. Add a regression test with duplicate messages from every source. Keep `FEAST_COORDINATION_TTL` above the worst-case source delay, but do not use the TTL for duplicate suppression.
4. Autoscale the query consumers on Kafka lag or oldest-message age, not pod CPU, and raise the partition count of `hc.applications.public.loan_applications` (four partitions cap useful replicas at four).
5. Retry or dead-letter a failed DWH lookup, and emit `hc.feature_timeout` for applications that never reach 3/3 (three of 108,000 were lost silently).
6. Before going past 100 requests/s: raise the Kafka broker memory limit (98 % used) and add an API replica (0.38 of 0.5 CPU per pod).
7. Enable Flink checkpointing and re-measure; this run had none.
8. No Triton batching change: serving had GPU and CPU headroom throughout.

## Drain, disk, and cleanup

Before the run, the host filesystem was 81% used (347 GiB used, 87 GiB free). After the main and diagnostic runs it was 82% used (352 GiB used, 82 GiB free); Kafka grew from 11 MiB to 3.2 GiB at the first post-run snapshot. The continued drain raised Kafka to 4.6 GiB before retention cleanup.

Final drain, completeness, disk state and cleanup:

- Final diagnostic drain (75/s, generator stopped 22:10:58): every consumer group at lag 0 at 22:12:50 (112 s), last decision row 104 s after the stop, longest submit-to-decision 129 s.
- Final unique readiness and decisions: 107,997 of 108,000 applications (main ramp plus diagnostic) have at least one decision row. The three without any (one at 50/s, two at 75/s) have no record on `hc.application_dwh`: the DWH consumer discards a failed lookup and moves on, and nothing emits `hc.feature_timeout` for them.
- Final timeout/DLQ counts: `hc.feature_timeout`, `hc.scoring.dlq` and `hc.decisions.dlq` all at 0 after the cleanup replay too.
- The 503 "Document storage unavailable: TimeoutError" on `stat_object` did not recur in 108,000 submissions (about 324,000 stat calls); the API logs hold no "Document storage" warning, and single submits after 75 to 130 s of idle also answered in 22 to 27 ms. The error can only come from the 5 s `asyncio.wait_for` in `services/loan-api/src/infrastructure/storage/documents.py`, so the earlier case was a transient stall of storage under host contention; log the elapsed time and the executor queue depth in that warning to explain a recurrence.
- Cleanup: 108,604 test applications (main ramp, diagnostic, one aborted attempt and two smoke runs), the same number of identities and 207,598 decision rows were deleted from `ops-postgres` by `created_at` (back to 27 applications, 46 status rows, 27 identities; database 8.5 MB after `VACUUM FULL`), and the 108,604 Feast feature keys of those applicants were deleted from Redis (27 kept; 160 MiB down to 18 MiB). Deleting the rows replays through Debezium: the consumers, Feast and scoring processed one delete record per application again (decision recorder answered `UNKNOWN_APPLICATION`, wrote nothing, no DLQ), which took about 12 minutes and added about 2 GB to Kafka. Next time scale the two consumers to 0 before deleting.
- Disk: host `/` 347 GB used before, 352 GB after the runs, 355 GB after the cleanup (79 GB free, 82 %). Left in place because it also holds earlier lab records and clears itself: Kafka (5.3 GB, capped by `retention.bytes` of 512 MiB per partition), ClickHouse (1.2 GB to 1.6 GB, mostly `system.query_log`) and 480 MB of Postgres WAL held by the Debezium slot until its next flush.
- Extra evidence for the bottleneck: during the 100/s hold `system.query_log` shows 55 concurrent queries, point lookups such as `SELECT * FROM application_external.bureau WHERE SK_ID_CURR = ...` taking 0.75 to 1.15 s and reading 1.7 million rows, and every table in `application_external` and `application_mart` has an empty sorting key (`ORDER BY tuple()` in `platform/analytics/data-warehouse/02-clickhouse-init.yaml`). Give the tables `ORDER BY (SK_ID_CURR)` before raising any CPU limit (fix 1). The query consumers also receive two records per application on `hc.applications.public.loan_applications` (the CDC row and the `APPLICATION_SUBMITTED` event) and look each one up, so the ClickHouse work is doubled (fix 2).
- Headroom elsewhere at 100/s: Kafka broker 2,502 MiB against its 2,560 MiB limit (98 %), each API pod 0.38 of 0.5 CPU, Postgres 0.55 CPU, Flink task managers 0.2 CPU, Triton 1.0 CPU. Raise the Kafka memory limit and add an API replica before pushing past 100/s.

Raw evidence remains on the lab host under `~/crs-logs/lt/`: request JSONL, decision mappings, readiness events, 30-second monitor samples, disk snapshots, and generated summaries. These files are mode 600. No secret value is present in this report.
