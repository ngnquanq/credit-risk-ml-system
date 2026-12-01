"""Daily immutable-snapshot refresh of the credit-risk ClickHouse marts."""

from __future__ import annotations

from datetime import datetime, timedelta

from airflow.decorators import dag, task

from warehouse_refresh import (
    ClickHouseHTTP,
    Snapshot,
    build_candidate,
    load_snapshot,
    pin_snapshot,
    publish_snapshot_pointers,
    stage_tables,
)


@dag(
    dag_id="refresh_credit_warehouse",
    description="Stage a checksummed S3 snapshot, validate it with dbt, then publish atomically.",
    schedule="0 1 * * *",
    start_date=datetime(2026, 1, 1),
    catchup=False,
    max_active_runs=1,
    default_args={
        "owner": "data-platform",
        "retries": 2,
        "retry_delay": timedelta(minutes=5),
        "execution_timeout": timedelta(hours=4),
    },
    tags=["warehouse", "credit-risk", "lab"],
)
def refresh_credit_warehouse():
    @task
    def resolve_immutable_snapshot() -> dict:
        import os
        import boto3
        from airflow.exceptions import AirflowSkipException

        bucket = os.environ["TRAINING_SNAPSHOT_BUCKET"]
        prefix = os.environ.get("TRAINING_SNAPSHOT_PREFIX", "snapshots")
        s3 = boto3.client("s3", endpoint_url=os.getenv("TRAINING_SNAPSHOT_S3_ENDPOINT"))
        snapshot = load_snapshot(s3, bucket, prefix)
        pin_snapshot(s3, snapshot)
        if snapshot.published:
            publish_snapshot_pointers(snapshot)
            raise AirflowSkipException(f"Snapshot {snapshot.snapshot_id} was already published")
        published_key = f"{prefix.strip('/')}/published/latest.json"
        try:
            published = s3.get_object(Bucket=bucket, Key=published_key)["Body"].read()
        except Exception as exc:
            if getattr(exc, "response", {}).get("Error", {}).get("Code") not in {"NoSuchKey", "404", "NotFound"}:
                raise
        else:
            import json
            current = json.loads(published)
            if current.get("snapshot_id") == snapshot.snapshot_id and current.get("manifest_sha256") == snapshot.manifest_sha256:
                raise AirflowSkipException(f"Snapshot {snapshot.snapshot_id} is already published")
        return {
            "snapshot_id": snapshot.snapshot_id,
            "created_at_utc": snapshot.created_at_utc,
            "manifest": snapshot.manifest,
            "bucket": snapshot.bucket,
            "prefix": snapshot.prefix,
            "manifest_key": snapshot.manifest_key,
            "manifest_sha256": snapshot.manifest_sha256,
        }

    @task
    def stage_snapshot(snapshot_data: dict) -> dict:
        import os
        import boto3
        snapshot = Snapshot(**snapshot_data)
        stage_tables(
            snapshot,
            boto3.client("s3", endpoint_url=os.getenv("TRAINING_SNAPSHOT_S3_ENDPOINT")),
            ClickHouseHTTP(),
        )
        return snapshot_data

    @task
    def validate_and_build_mart(snapshot_data: dict) -> dict:
        snapshot = Snapshot(**snapshot_data)
        client = ClickHouseHTTP()
        client.execute(f"CREATE DATABASE IF NOT EXISTS `{snapshot.candidate_database}` ENGINE = Atomic")
        build_candidate(snapshot)
        return snapshot_data

    @task
    def publish_valid_mart(snapshot_data: dict) -> None:
        import warehouse_refresh
        snapshot = Snapshot(**snapshot_data)
        warehouse_refresh.publish_candidate(snapshot, ClickHouseHTTP())

    manifest = resolve_immutable_snapshot()
    staged = stage_snapshot(manifest)
    built = validate_and_build_mart(staged)
    publish_valid_mart(built)


refresh_credit_warehouse()
