# ADR-0019: CDC is the only application event source

## Status

Accepted.

## Date

2026-11-27

## Deciders

Project owner (solution architect).

## Serves

- **Outcomes:** reliable and measurable credit decisions
- **Epics:** E3 readiness, E5 decision delivery
- **Quality attributes:** consistency, reliability, operability, performance

## Context

Submitting an application used to write the PostgreSQL row and also publish an `APPLICATION_SUBMITTED` message to the
Debezium topic. Debezium then published the committed row to the same topic. The two lookup consumers accepted both
shapes, so they queried ClickHouse twice per application.

The 2026-11-27 full-flow load test measured this amplification. Each application produced two source records for the
lookup consumers. It doubled work at the first saturated component, ClickHouse. Three of 108,000 applications never
received a decision because a DWH lookup failure was logged and discarded while the consumer offset advanced.

The API has no application-edit endpoint. Bureau and DWH lookups depend only on `sk_id_curr`. Application field changes
belong to the Flink application stream.

## Decision

We will use Debezium CDC as the only source of application events.

- The submit workflow only commits the application row. It does not publish to Kafka.
- The bureau and DWH consumers process only Debezium create and snapshot records with an `after` row.
- They commit offsets manually, after every output or DLQ delivery in the consumed batch is acknowledged.
- Transient lookup failures (timeouts, connection errors) use bounded exponential retry per record. If they still fail,
  the warehouse is treated as unavailable: the consumer produces and commits nothing for the batch, seeks back to its
  first offsets and replays it after a pause that doubles up to `ENRICHMENT_MAX_PAUSE_S` (30 s). An outage therefore
  becomes a backlog that drains when the warehouse returns, never a flood of DLQ records or manual reviews.
- Malformed records, invalid identifiers and non-transient lookup errors (poison records) go to the shared enrichment DLQ
  with the original key and value plus source and failure metadata.
- Updates, deletes, tombstones, and non-Debezium records are intentional skips and are committed.
- Operators inspect the DLQ with a dry-run replay tool and must pass `--apply` to republish original records.

A transactional outbox is the next delivery design step. It would provide an application-owned, stable event contract
and an atomic database transaction. It also adds an outbox table, relay lifecycle, retention, and duplicate-delivery
handling. Until that ADR is accepted and built, consumers depend on Debezium's table-shaped contract.

## Alternatives Considered

| Option | Pros | Cons |
|--------|------|------|
| Keep the API publish and ignore CDC | Stable application message | The publish is not atomic with the row commit; a crash can lose or invent an event. |
| Keep both and deduplicate in consumers | Small API change | Preserves two producers and wastes broker and consumer work. Dedupe state adds another failure mode. |
| Debezium only | One event per committed row; removes measured duplicate lookups | Consumers remain coupled to a table-shaped CDC envelope. |
| Transactional outbox now | Atomic write and stable event contract | More schema, relay, retention, and operations work than this load-test fix. |

## Consequences

### Positive

- A committed application has one authoritative event path.
- Lookup load is no longer doubled by the API publisher.
- A source record is never committed without an output, a DLQ record, or an explicit skip classification.
- DLQ records retain the original bytes and enough source metadata for controlled replay.

### Negative

- Debezium envelope and table column changes are consumer contract changes.
- At-least-once replay can duplicate an output after a crash between output delivery and offset commit. Downstream
  processing must remain idempotent.
- A poison record remains in the DLQ until an operator fixes the cause and explicitly replays it.

### Risks

- A Debezium outage delays all new application processing. Database reconciliation and connector monitoring remain
  necessary.
- Replaying before the underlying data or schema problem is fixed can return the record to the DLQ.

## Compliance

- Consumer tests cover accepted CDC operations, intentional skips, malformed records, invalid identifiers, outage
  pause and replay, required DLQ headers, acknowledged delivery, and synchronous offset commit.
- Workflow tests require application persistence without a scoring gateway.
- Infrastructure tests reject `SELECT *` in the lookup paths and require parameterized identifiers.
- Topic tests require deployment topic values to come from the shared-topics ConfigMap.
- The prescribed unit, integration, Ruff, and import-linter gates run before release.

## Notes

**From project evidence.**

- [Full-flow load test, 2026-11-27](../03-handoff/loadtest-2026-11-27-full-flow.md): ClickHouse saturated first;
  lookup work was doubled; three applications were silently lost after DWH lookup failures.

**From sources reviewed through NotebookLM; wording and page references were supplied by the design brief and were not
independently verified here.**

- Reis and Housley, *Fundamentals of Data Engineering*, chapter 5 page 180: idempotent processing; chapter 7 page 250:
  failed-record handling.
- Strengholt, *Data Management at Scale*, chapter 6 page 196: dead-letter queues.
- Richards and Ford, *Fundamentals of Software Architecture*, chapter 14 page 201: client acknowledgement mode.
- Siddiqi, *Intelligent Credit Scoring*, chapter 12: manual review is for marginal credit risk, not infrastructure
  delivery failure.

**Inference from the evidence and sources.**

- CDC-only is the smallest safe fix because this API cannot edit an application after submission.
- Manual commit plus a replayable DLQ is preferable to converting infrastructure failures into credit manual-review
  decisions.
- The transactional outbox is the preferred later boundary when a stable domain event contract is worth its added
  operational cost.
