# Aggregate status history mart

## BI report interface

Connect BI to `application_mart.mart_status_history_daily`. Its grain is one
UTC calendar date and status value. The stable report fields are:

| Column | Meaning |
| --- | --- |
| `status_date` | UTC date on which the event was created |
| `status` | Operational status category |
| `status_event_count` | Canonical event count for the date and status |
| `applications_affected` | Distinct applications with an event in the group |
| `event_id_present_count` | Canonical events with a non-null event identifier |

Example trend query:

```sql
SELECT status_date, status, status_event_count, applications_affected
FROM application_mart.mart_status_history_daily
WHERE status_date >= today() - 30
ORDER BY status_date, status;
```

The report relation contains no application identifier, event identifier,
actor, or metadata. Treat status values and low-volume aggregates according to
the organization's reporting access policy.

`status-history-sync` reads `public.application_status_log` through a PostgreSQL
read-only connection and mirrors the append-only rows into
`application_dwh.application_status_log`. It does not read application records,
write to PostgreSQL, or copy data from the operational database back into the
source. The raw mirror includes event metadata and must remain restricted to the
sync service and ClickHouse administrators.

The five-minute sync starts near the highest mirrored `id` and re-reads the last
1,000 IDs. The ClickHouse `ReplacingMergeTree` key is the source primary key, so
overlap scans and job retries converge on one row per ID. A daily full read
reconciles any transaction that remained open longer than the overlap window.
Non-null `event_id` values are unique in PostgreSQL; the dbt aggregate also
deduplicates by event ID (and by source ID for legacy rows without one).

BI-facing relations are `application_mart.mart_status_history_daily` and
`application_mart.mart_decision_reporting_daily`. The latter uses the
`decision_reporting_feed` view introduced by
`services/loan-api/schema/011_decision_reporting_feed.sql`. Its dimensions are
UTC date, record kind, recommendation, final disposition, band, model name and
version, feature set hash, policy version, score orientation, rollout
assignment, shadow model version/band/orientation, and evidence status. It
reports record counts, score mean/median/95th percentile, mean threshold,
shadow score counts/mean/error counts, and legacy record counts.

The sync allowlists scalar projection columns. It deliberately omits
`application_key`, `recorded_by`, `reviewer`, `reason_codes`, `reasons`, and
`final_reason_code`; those fields are not mirrored into ClickHouse. BI relations
are aggregate-only and expose no application identifiers, people fields, or
reason payloads.

The `status_history_bi` Airflow DAG runs both incremental syncs every five
minutes and performs full reconciliations on the first run of each UTC day. It
builds both dbt models in a run-specific candidate database; attached dbt tests
must pass before the DAG exchanges either candidate table into
`application_mart`. Failed builds leave the published report tables unchanged.
The DAG has one active run at a time. Configure an Airflow Connection named
`status_history_reader` with the read-only PostgreSQL DSN. The DAG fetches that
connection only inside the source-sync task and passes it to the sync
subprocess; do not add the DSN to the chart's shared `extraEnvFrom` secret.
The role must have read-only access to `public.application_status_log` and
`public.decision_reporting_feed`. The source migration creates the view but
does not grant access to it, so the source/database owner must separately grant
`SELECT` on that view to the read-only BI role. Keep this grant scoped to the
view columns consumed by the sync; a table-level grant would also expose
application keys, actor fields, and reason payloads from the view. The required
column grant is (each migration that appends a column to the view, 013, 014, 016 and 017, needs its column added here and granted; a column that exists without the grant stops the sync with an error naming it, instead of writing NULL):

```sql
GRANT SELECT (
  source_record_id, source_event_id, recorded_at, record_kind,
  recommendation, final_disposition, band, score, model_name,
  model_version, feature_set_sha256, policy_version, threshold,
  score_orientation, rollout_assignment, model_decided_at,
  shadow_model_version, shadow_score, shadow_band, shadow_threshold,
  shadow_score_orientation, shadow_error, evidence_status,
  channel, reason_code_list, primary_reason, application_ref,
  approve_below, reject_above, bureau_segment, feature_coverage, missing_groups
)
ON public.decision_reporting_feed TO <read_only_bi_role>;
```

The source migration currently does not include this grant. The source worker
or database owner must add/apply it before enabling the DAG. Do not grant access
to application, identity, or feature tables.

## Scheduler handoff

The existing Kubernetes CronJobs are in
`platform/analytics/data-warehouse/status-history-sync.yaml`. Do not enable
`status_history_bi` while either CronJob is active, and do not edit that
image-owned manifest during the handoff. Suspend both running CronJobs first:

```bash
kubectl -n data-services patch cronjob status-history-sync \
  --type=merge -p '{"spec":{"suspend":true}}'
kubectl -n data-services patch cronjob status-history-reconcile \
  --type=merge -p '{"spec":{"suspend":true}}'
kubectl -n data-services get cronjob status-history-sync status-history-reconcile
```

After confirming both show `SUSPEND=True`, enable the Airflow DAG in the UI or
run:

```bash
kubectl -n data-services exec deploy/credit-warehouse-airflow-scheduler -- \
  airflow dags unpause status_history_bi
```

To roll back scheduling, pause the Airflow DAG first, verify it has no active
run, then resume the CronJobs:

```bash
kubectl -n data-services exec deploy/credit-warehouse-airflow-scheduler -- \
  airflow dags pause status_history_bi
kubectl -n data-services patch cronjob status-history-sync \
  --type=merge -p '{"spec":{"suspend":false}}'
kubectl -n data-services patch cronjob status-history-reconcile \
  --type=merge -p '{"spec":{"suspend":false}}'
```

Airflow DAGs are created paused by the existing chart configuration. Keep them
paused until the two CronJobs are suspended and the view grant, secret, and
ClickHouse table access are ready.

Before applying the sync CronJobs, provision the `bi-status-history-reader`
Secret in `data-services` with a `dsn` key. The database role in that DSN should
have `CONNECT` on `operations`, `USAGE` on `public`, and `SELECT` on
`public.application_status_log` only. Keep the DSN in the cluster secret store;
do not commit a populated Secret manifest. Apply the ClickHouse initialization
before the sync CronJobs so the destination table exists.

Run the existing dbt job after the mirror is populated to refresh the aggregate
mart. A failed dbt run does not change the operational source or the raw mirror.

## dbt image releases

The dbt-only Kustomization at `dbt/` (used by the existing `make k8s-dbt`
target) includes only the transform Job and resolves `dbt-clickhouse:dev`.
Status CronJobs are isolated under `status-sync/`. The parent
`platform/analytics/data-warehouse/` Kustomization aggregates both workloads
and applies the shared local image component once. This avoids activating
scheduled status sync when `make k8s-dbt` runs.

For production, run `scripts/release/release-dbt-image.sh` from a clean Git
worktree with registry push access. It builds and pushes
`ngnquanq/dbt-clickhouse:<UTC timestamp>-<full Git SHA>` (override the
repository with `DBT_IMAGE_REPOSITORY`) and writes the corresponding image
component under `dbt/prod/release-image`. Render the production workload with
`kubectl kustomize --load-restrictor LoadRestrictionsNone platform/analytics/data-warehouse/dbt/prod`
and review its image references before integrating the output into deployment
automation. The generated component pins by registry digest and keeps the
UTC+SHA tag alongside it for lookup. Configure the registry to reject tag
overwrites; unique tags alone cannot enforce that policy.

Integration hooks: retain `dbt-clickhouse:dev` in the existing Makefile local
build, and invoke the dedicated script for release publication. Airflow chart
and bundled Airflow image changes are outside this scope; coordinate their
release separately if the Airflow dbt runtime must move in lockstep.

## Model monitoring and governance tables (BI)

Database `model_monitoring` (DDL: `ml_data_mart/ddl/model_monitoring.sql`, idempotent, `make reporting-schema`; the
warehouse refresh also runs it before dbt). Tables are ReplacingMergeTree: read them with `FINAL`. Writers:
`services/model-lifecycle/monitoring` (daily stability rows) and `services/model-lifecycle/reporting-publish`
(thresholds, model versions, sign-offs, score bin edges, development gains), both as ClickHouse user
`model_monitoring_writer` (INSERT/ALTER on `model_monitoring.*` only). The user is defined by
`model-monitoring-writer.users.xml` in this folder; `make reporting-writer-user` generates the password, stores it in
Secret `model-monitoring-writer` (namespace `kserve`) and merges only its sha256 into ConfigMap `clickhouse-extra-users`.
`decision_reporting_feed` in `application_dwh` also carries `reason_code_list` and `primary_reason` (migration 013); the
decision marts `mart_decision_mix_daily`, `mart_final_score_daily`, `mart_override_matrix_daily` and
`mart_reason_codes_daily` are built and published with the other reporting marts.

`application_mart_control.reporting_swap_progress` tracks reporting tables by run ID. A `swapped` row with a UTC timestamp supersedes the `pending` row for the same run and table. Retrying the same run ID resumes from the validated candidate and logs previously completed swaps.
