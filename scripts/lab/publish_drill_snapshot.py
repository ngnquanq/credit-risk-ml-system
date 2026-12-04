"""Publish one controlled labelled snapshot: CSV, manifest and the published/latest.json pointer.

Runs in the one-off Job (platform/ml/training-data-storage/snapshot-writer/publish-job.yaml) with the snapshot-writer identity.
Env: SNAPSHOT_ID, CSV_PATH, BUCKET, S3_ENDPOINT, PREFIX (default snapshots), DRILL_ID (set: the snapshot declares new_labels).
"""
import hashlib
import json
import os
from datetime import datetime, timezone

import boto3


def manifest_for(snapshot_id: str, key: str, body: bytes, rows: int, now: datetime, drill_id: str = "") -> dict:
    manifest = {"schema_version": 1, "snapshot_id": snapshot_id, "created_at_utc": now.isoformat(),
                "tables": {"application_train": {"key": key, "sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body),
                                                 "row_count": rows, "format": "csv"}}}
    if drill_id:
        manifest["new_labels"] = {"count": rows, "outcomes_through_utc": now.isoformat(), "drill_id": drill_id,
                                  "note": "controlled test data for the lab drill, not real matured outcomes"}
    return manifest


def main() -> None:
    sid, prefix = os.environ["SNAPSHOT_ID"], os.environ.get("PREFIX", "snapshots").strip("/")
    body = open(os.environ["CSV_PATH"], "rb").read()
    rows = body.decode().count("\n") - 1
    now = datetime.now(timezone.utc)
    client = boto3.client("s3", endpoint_url=os.environ["S3_ENDPOINT"])
    bucket = os.environ["BUCKET"]
    key = f"{prefix}/{sid}/application_train.csv"
    manifest = json.dumps(manifest_for(sid, key, body, rows, now, os.environ.get("DRILL_ID", "")), sort_keys=True).encode()
    manifest_key = f"{prefix}/{sid}/manifest.json"
    client.put_object(Bucket=bucket, Key=key, Body=body)
    client.put_object(Bucket=bucket, Key=manifest_key, Body=manifest)
    pointer = json.dumps({"schema_version": 1, "snapshot_id": sid, "manifest_key": manifest_key,
                          "manifest_sha256": hashlib.sha256(manifest).hexdigest(), "published_at_utc": now.isoformat()},
                         sort_keys=True).encode()
    client.put_object(Bucket=bucket, Key=f"{prefix}/published/history/{sid}.json", Body=pointer)
    client.put_object(Bucket=bucket, Key=f"{prefix}/published/latest.json", Body=pointer)
    print(json.dumps({"published": sid, "rows": rows, "new_labels": bool(os.environ.get("DRILL_ID"))}))


if __name__ == "__main__":
    main()
