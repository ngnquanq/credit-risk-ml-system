# Decision Recording and Reporting Implementation Plan

> **Historical.** This is a dated implementation plan. The code and the current documentation are the source of truth; do not follow it as instructions.

Extend the existing Loan API decision recorder and final decision workflow to capture decision evidence when it is produced. Use Airflow to reconcile that evidence and publish verified ClickHouse aggregates for management BI.

## Record decisions at the source

- [ ] Inventory the existing automated decision, final disposition and shadow scoring records. Keep PostgreSQL as the authoritative source for customer decisions. Commit final dispositions and their audit evidence together. Deduplicate consumed events by stable event ID and acknowledge them after the database commit.
- [ ] Persist the minimum evidence needed to reproduce each decision: internal application key, event ID and timestamps, model and policy versions, recommendation, final disposition, structured reason codes and rollout assignment when available. Record shadow results separately as advisory evidence and retain the threshold and score orientation used for comparison.
- [ ] Represent missing historical evidence explicitly. Keep raw feature vectors and direct identifiers out of the reporting feed. Apply the [production encryption checks](2026-11-30-production-encryption.md) to the decision store, warehouse connections and backups.

## Reconcile and publish with Airflow

- [ ] Add a DAG under `services/warehouse-orchestration/dags`. Reuse the status history sync and warehouse publishing patterns. Extract new or changed decisions from a read-only source using a persistent checkpoint with replay support, stage by event ID and reconcile before publishing.
- [ ] Publish submission-cohort conversion, review age, override direction and reason-code coverage, and paired champion–challenger swap sets. Expose denominators, freshness and unmatched record counts. Limit BI access to aggregates.
- [ ] Advance the checkpoint only after successful publication. On validation failure retain the last verified aggregates, alert the data owner and include the Airflow run ID for investigation. Keep funding and repayment joins pending until authoritative sources are available.

## Acceptance checks

- [ ] An automated decision, a manual override and a shadow score each appear once after duplicate delivery, task retry and historical replay.
- [ ] A late final decision updates the original submission cohort. A missing shadow score reduces pair coverage and stays out of the swap denominator.
- [ ] Source counts reconcile for the same time window and filters. A failed reconciliation preserves the previous published result. BI credentials cannot query the restricted evidence tables.
