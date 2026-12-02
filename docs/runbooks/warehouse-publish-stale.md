# Warehouse publish is stale

**Notice.** `CreditWarehousePublishStale`: `crs_warehouse_last_publish_timestamp_seconds` is older than 30 hours. BI dashboards show old data; scoring and decisions are unaffected.

**What already happens.** The DAG `refresh_credit_warehouse` retries and keeps the last good publish in place.

**Do.**
1. Open the Airflow run of `refresh_credit_warehouse`; find the failed task.
2. Check the snapshot manifest checksum, schema and keys, then the dbt test results of the run.
3. Fix the cause (source extract, ClickHouse capacity, a failing dbt test) and retry the same snapshot. Do not skip the failing test.

**Confirm.** The publish timestamp advances and mart row counts reconcile with the source.
