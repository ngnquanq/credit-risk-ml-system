"""Fail-closed, snapshot-based ClickHouse warehouse refresh helpers.

The S3 manifest and its data objects are immutable inputs. All loads and dbt
builds happen in run-specific databases; the stable mart database is exchanged
only after the complete dbt test suite passes.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Iterable
from urllib.parse import urlparse

import boto3
import requests
from snapshot_publication import immutable_manifest_key, publication_time


REQUIRED_TABLES = {
    "application_train": "application_train.csv",
    "application_test": "application_test.csv",
    "bureau": "bureau.csv",
    "bureau_balance": "bureau_balance.csv",
    "previous_application": "previous_application.csv",
    "pos_cash_balance": "POS_CASH_balance.csv",
    "installments_payments": "installments_payments.csv",
    "credit_card_balance": "credit_card_balance.csv",
}
IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class Snapshot:
    snapshot_id: str
    created_at_utc: str
    manifest: dict[str, Any]
    bucket: str
    prefix: str
    manifest_key: str
    manifest_sha256: str
    published: bool = False

    def _database_suffix(self) -> str:
        slug = re.sub(r"[^A-Za-z0-9_]", "_", self.snapshot_id)
        suffix = hashlib.sha256(self.snapshot_id.encode("utf-8")).hexdigest()[:12]
        return f"{slug}_{suffix}"

    @property
    def staging_database(self) -> str:
        return f"application_dwh_stage_{self._database_suffix()}"

    @property
    def candidate_database(self) -> str:
        return f"application_mart_v_{self._database_suffix()}"


def _s3_uri(uri: str) -> tuple[str, str]:
    parsed = urlparse(uri)
    if parsed.scheme != "s3" or not parsed.netloc or not parsed.path.lstrip("/"):
        raise ValueError(f"Expected s3://bucket/key URI, got {uri!r}")
    return parsed.netloc, parsed.path.lstrip("/")


def _read_s3(s3: Any, bucket: str, key: str) -> bytes:
    body = s3.get_object(Bucket=bucket, Key=key)["Body"]
    return body.read()


def load_snapshot(s3: Any, bucket: str, prefix: str) -> Snapshot:
    """Resolve latest.json and verify the immutable manifest and table contract.

    `latest.json` is a small pointer with `snapshot_id`, `manifest_key`, and
    `manifest_sha256`. It may change; the referenced manifest and table objects
    must be immutable and scoped below `<prefix>/<snapshot_id>/`.
    """
    prefix = prefix.strip("/")
    pointer_key = f"{prefix}/latest.json" if prefix else "latest.json"
    pointer = json.loads(_read_s3(s3, bucket, pointer_key))
    manifest_key = immutable_manifest_key(pointer, prefix)
    snapshot_id = pointer["snapshot_id"]
    expected_prefix = f"{prefix}/{snapshot_id}/" if prefix else f"{snapshot_id}/"
    manifest_bytes = _read_s3(s3, bucket, manifest_key)
    digest = hashlib.sha256(manifest_bytes).hexdigest()
    if digest != pointer.get("manifest_sha256"):
        raise ValueError("manifest checksum does not match latest.json")
    registry_key = f"{prefix}/manifests/{snapshot_id}.json" if prefix else f"manifests/{snapshot_id}.json"
    try:
        registered = json.loads(_read_s3(s3, bucket, registry_key))
    except Exception as exc:
        error_code = getattr(exc, "response", {}).get("Error", {}).get("Code")
        if error_code not in {"NoSuchKey", "404", "NotFound"}:
            raise
    else:
        if registered.get("manifest_sha256") != digest or registered.get("manifest_key") != manifest_key:
            raise ValueError("snapshot_id has already been observed with a different manifest checksum or key")
    manifest = json.loads(manifest_bytes)
    if manifest.get("schema_version") != 1 or manifest.get("snapshot_id") != snapshot_id:
        raise ValueError("unsupported or mismatched snapshot manifest")
    created_at = manifest.get("created_at_utc")
    try:
        parsed_created_at = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("created_at_utc must be an ISO-8601 timestamp") from exc
    if parsed_created_at.tzinfo is None or parsed_created_at.utcoffset() is None:
        raise ValueError("created_at_utc must include a UTC offset")
    tables = manifest.get("tables")
    if not isinstance(tables, dict):
        raise ValueError("manifest tables must be an object")
    missing = sorted(set(REQUIRED_TABLES) - set(tables))
    if missing:
        raise ValueError(f"manifest missing required tables: {', '.join(missing)}")
    for name, entry in tables.items():
        if not IDENTIFIER_RE.fullmatch(name) or not isinstance(entry, dict):
            raise ValueError(f"invalid table entry {name!r}")
        key = entry.get("key")
        if not isinstance(key, str) or not key.startswith(expected_prefix):
            raise ValueError(f"table {name} key must be inside the immutable snapshot prefix")
        if entry.get("format") != "csv":
            raise ValueError(f"table {name} format must be csv")
        if not re.fullmatch(r"[0-9a-f]{64}", str(entry.get("sha256", ""))):
            raise ValueError(f"table {name} requires a lowercase SHA-256 digest")
        if not isinstance(entry.get("bytes"), int) or entry["bytes"] <= 0:
            raise ValueError(f"table {name} bytes must be positive")
        if not isinstance(entry.get("row_count"), int) or entry["row_count"] <= 0:
            raise ValueError(f"table {name} row_count must be positive")
    train_checks = tables["application_train"].get("checks", {})
    if "TARGET" not in train_checks.get("not_null", []):
        raise ValueError("application_train manifest must require TARGET not null")
    if "SK_ID_CURR" not in train_checks.get("unique", []):
        raise ValueError("application_train manifest must require SK_ID_CURR unique")
    published = False
    history_key = f"{prefix}/published/history/{snapshot_id}.json" if prefix else f"published/history/{snapshot_id}.json"
    try:
        history = json.loads(_read_s3(s3, bucket, history_key))
    except Exception as exc:
        error_code = getattr(exc, "response", {}).get("Error", {}).get("Code")
        if error_code not in {"NoSuchKey", "404", "NotFound"}:
            raise
    else:
        if history.get("manifest_sha256") != digest:
            raise ValueError("snapshot_id has already been published with a different manifest checksum")
        if history.get("manifest_key") != manifest_key:
            raise ValueError("snapshot_id has already been published with a different manifest key")
        published = True
    return Snapshot(snapshot_id, str(created_at), manifest, bucket, prefix, manifest_key, digest, published)


def pin_snapshot(s3: Any, snapshot: Snapshot) -> None:
    """Pin a snapshot id to one manifest digest before any staging side effects."""
    key = f"{snapshot.prefix}/manifests/{snapshot.snapshot_id}.json" if snapshot.prefix else f"manifests/{snapshot.snapshot_id}.json"
    body = json.dumps({
        "snapshot_id": snapshot.snapshot_id,
        "manifest_key": snapshot.manifest_key,
        "manifest_sha256": snapshot.manifest_sha256,
    }, sort_keys=True).encode("utf-8")
    try:
        s3.put_object(Bucket=snapshot.bucket, Key=key, Body=body, ContentType="application/json", IfNoneMatch="*")
    except Exception as exc:
        error_code = getattr(exc, "response", {}).get("Error", {}).get("Code")
        if error_code not in {"PreconditionFailed", "412", "ConditionalRequestConflict"}:
            raise
        current = json.loads(_read_s3(s3, snapshot.bucket, key))
        if current.get("manifest_sha256") != snapshot.manifest_sha256 or current.get("manifest_key") != snapshot.manifest_key:
            raise ValueError("snapshot_id has already been pinned to a different manifest") from exc


def verify_payload(payload: bytes, entry: dict[str, Any]) -> list[dict[str, str]]:
    if len(payload) != entry["bytes"]:
        raise ValueError("CSV byte count does not match manifest")
    if hashlib.sha256(payload).hexdigest() != entry["sha256"]:
        raise ValueError("CSV SHA-256 does not match manifest")
    try:
        rows = csv.DictReader(io.StringIO(payload.decode("utf-8-sig")))
        if not rows.fieldnames:
            raise ValueError("CSV has no header")
        if len(set(rows.fieldnames)) != len(rows.fieldnames):
            raise ValueError("CSV contains duplicate column names")
        if any(not IDENTIFIER_RE.fullmatch(name or "") for name in rows.fieldnames):
            raise ValueError("CSV contains an invalid column identifier")
        materialized = list(rows)
    except UnicodeDecodeError as exc:
        raise ValueError("CSV must be UTF-8 encoded") from exc
    if len(materialized) != entry["row_count"]:
        raise ValueError("CSV row count does not match manifest")
    return materialized


def _quote_identifier(name: str) -> str:
    if not IDENTIFIER_RE.fullmatch(name):
        raise ValueError(f"unsafe ClickHouse identifier {name!r}")
    return f"`{name}`"


def _infer_type(values: Iterable[str]) -> str:
    values = list(values)
    sample = [value for value in values if value not in (None, "")]
    nullable = len(sample) != len(values)
    if not sample:
        return "Nullable(String)"
    if all(re.fullmatch(r"-?\d+", value) for value in sample):
        base = "Int64"
    else:
        try:
            for value in sample:
                float(value)
            base = "Float64"
        except ValueError:
            base = "String"
    return f"Nullable({base})" if nullable else base


def _http_url(host: str) -> str:
    host = host.removeprefix("http://").removeprefix("https://").rstrip("/")
    return f"http://{host}:{os.getenv('CLICKHOUSE_HTTP_PORT', '8123')}/"


class ClickHouseHTTP:
    def __init__(self) -> None:
        self.url = _http_url(os.environ["CLICKHOUSE_HOST"])
        self.auth = (os.environ["CLICKHOUSE_USER"], os.environ["CLICKHOUSE_PASSWORD"])
        self.timeout = int(os.getenv("CLICKHOUSE_TIMEOUT_SECONDS", "900"))

    def execute(self, sql: str, data: Any = None, *, parameters: dict[str, str] | None = None) -> str:
        response = requests.post(
            self.url,
            params={
                "query": sql,
                "input_format_csv_empty_as_default": "1",
                "date_time_input_format": "best_effort",
                **{f"param_{name}": value for name, value in (parameters or {}).items()},
            },
            data=data,
            auth=self.auth,
            timeout=self.timeout,
        )
        if not response.ok:
            raise RuntimeError(f"ClickHouse query failed ({response.status_code}): {response.text[:1000]}")
        return response.text

    def count(self, database: str, table: str) -> int:
        return int(self.execute(f"SELECT count() FROM {_quote_identifier(database)}.{_quote_identifier(table)} FORMAT TabSeparated").strip())


def stage_tables(snapshot: Snapshot, s3: Any, client: ClickHouseHTTP) -> None:
    db = snapshot.staging_database
    client.execute(f"CREATE DATABASE IF NOT EXISTS {_quote_identifier(db)} ENGINE = Atomic")
    for table, entry in snapshot.manifest["tables"].items():
        with tempfile.NamedTemporaryFile(prefix=f"warehouse-{table}-", suffix=".csv") as local_csv:
            digest = hashlib.sha256()
            byte_count = 0
            response = s3.get_object(Bucket=snapshot.bucket, Key=entry["key"])
            for chunk in response["Body"].iter_chunks(chunk_size=8 * 1024 * 1024):
                if chunk:
                    local_csv.write(chunk)
                    digest.update(chunk)
                    byte_count += len(chunk)
            local_csv.flush()
            if byte_count != entry["bytes"] or digest.hexdigest() != entry["sha256"]:
                raise ValueError(f"{table} bytes or SHA-256 does not match manifest")
            header, sample, row_count = _inspect_csv(local_csv.name)
            if row_count != entry["row_count"]:
                raise ValueError(f"{table} row count does not match manifest")
            column_sql = ", ".join(
                f"{_quote_identifier(column)} {_infer_type([row.get(column) for row in sample])}"
                for column in header
            )
            table_id = _quote_identifier(table)
            client.execute(f"DROP TABLE IF EXISTS {_quote_identifier(db)}.{table_id}")
            client.execute(f"CREATE TABLE {_quote_identifier(db)}.{table_id} ({column_sql}) ENGINE = MergeTree ORDER BY tuple()")
            with open(local_csv.name, "rb") as csv_body:
                client.execute(f"INSERT INTO {_quote_identifier(db)}.{table_id} FORMAT CSVWithNames", csv_body)
        loaded = client.count(db, table)
        if loaded != entry["row_count"]:
            raise ValueError(f"ClickHouse row count mismatch for {table}: expected {entry['row_count']}, got {loaded}")
        _validate_checks(client, db, table, entry.get("checks", {}))


def _inspect_csv(path: str, sample_size: int = 2000) -> tuple[list[str], list[dict[str, str]], int]:
    """Count a CSV without retaining its rows; keep only a bounded type sample."""
    sample: list[dict[str, str]] = []
    count = 0
    with open(path, "r", encoding="utf-8-sig", newline="") as handle:
        rows = csv.DictReader(handle)
        header = rows.fieldnames or []
        if not header:
            raise ValueError("CSV has no header")
        if len(set(header)) != len(header) or any(not IDENTIFIER_RE.fullmatch(name or "") for name in header):
            raise ValueError("CSV has duplicate or invalid column names")
        for row in rows:
            if None in row:
                raise ValueError("CSV row has more columns than its header")
            if count < sample_size:
                sample.append(row)
            count += 1
    return header, sample, count


def _validate_checks(client: ClickHouseHTTP, database: str, table: str, checks: dict[str, Any]) -> None:
    relation = f"{_quote_identifier(database)}.{_quote_identifier(table)}"
    for column in checks.get("not_null", []):
        quoted = _quote_identifier(column)
        count = int(client.execute(f"SELECT countIf(isNull({quoted})) FROM {relation} FORMAT TabSeparated").strip())
        if count:
            raise ValueError(f"not_null check failed for {table}.{column}: {count} null rows")
    for column in checks.get("unique", []):
        quoted = _quote_identifier(column)
        duplicates = int(client.execute(f"SELECT count() FROM (SELECT {quoted} FROM {relation} GROUP BY {quoted} HAVING count() > 1) FORMAT TabSeparated").strip())
        if duplicates:
            raise ValueError(f"unique check failed for {table}.{column}: {duplicates} duplicate values")


def build_candidate(snapshot: Snapshot) -> None:
    candidate = snapshot.candidate_database
    env = os.environ.copy()
    env.update({
        "WAREHOUSE_SOURCE_DATABASE": snapshot.staging_database,
        "DBT_TARGET_DATABASE": candidate,
        "DBT_CLICKHOUSE_HOST": os.environ["CLICKHOUSE_HOST"],
    })
    project_dir = os.getenv("DBT_PROJECT_DIR", "/opt/ml_data_mart")
    subprocess.run(
        # Reviewed: argv is operator deploy config (DBT_EXECUTABLE), not request data; no shell.
        [os.getenv("DBT_EXECUTABLE", "dbt"), "build", "--project-dir", project_dir, "--profiles-dir", project_dir, "--target", "gold", "--selector", "snapshot"],  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args
        check=True,
        env=env,
        timeout=int(os.getenv("DBT_TIMEOUT_SECONDS", "7200")),
    )


def publish_candidate(snapshot: Snapshot, client: ClickHouseHTTP) -> None:
    immutable_manifest_key({"snapshot_id": snapshot.snapshot_id, "manifest_key": snapshot.manifest_key}, snapshot.prefix)
    candidate = snapshot.candidate_database
    # Existing application_mart tables are a stable serving surface and remain
    # untouched. New consumers resolve one published database through this
    # single-row latest view; every candidate database is immutable and retained.
    client.execute("CREATE DATABASE IF NOT EXISTS application_mart_control ENGINE = Atomic")
    client.execute(
        "CREATE TABLE IF NOT EXISTS application_mart_control.publication_events "
        "(snapshot_id String, database_name String, manifest_key String, manifest_sha256 String, "
        "published_at_utc DateTime64(3, 'UTC')) ENGINE = MergeTree ORDER BY published_at_utc"
    )
    client.execute(
        "CREATE OR REPLACE VIEW application_mart_control.current_publication AS "
        "SELECT snapshot_id, database_name, manifest_key, manifest_sha256, published_at_utc "
        "FROM application_mart_control.publication_events ORDER BY published_at_utc DESC LIMIT 1"
    )
    existing = client.execute(
        "SELECT database_name, manifest_key, manifest_sha256, published_at_utc "
        "FROM application_mart_control.publication_events WHERE snapshot_id = {snapshot_id:String} "
        "ORDER BY published_at_utc DESC LIMIT 1 FORMAT TabSeparated",
        parameters={"snapshot_id": snapshot.snapshot_id},
    ).strip()
    identity = (candidate, snapshot.manifest_key, snapshot.manifest_sha256)
    if existing:
        *recorded_identity, clickhouse_time = existing.split("\t")
        if tuple(recorded_identity) != identity:
            raise ValueError("snapshot_id has already been published with a different candidate or manifest")
        published_at = datetime.fromisoformat(clickhouse_time).replace(tzinfo=timezone.utc)
    else:
        published_at = datetime.now(timezone.utc)
        clickhouse_time = published_at.replace(tzinfo=None).isoformat(sep=" ", timespec="milliseconds")
        values = "\t".join((snapshot.snapshot_id, *identity, clickhouse_time))
        client.execute("INSERT INTO application_mart_control.publication_events FORMAT TabSeparated", values.encode())
    _publish_snapshot_pointer(snapshot, published_at.isoformat(timespec="milliseconds"), client)
    try:
        _push_publish_metric()
    except requests.RequestException:
        # Metrics must not turn a successful data publication into a failed DAG.
        pass


def _publish_snapshot_pointer(snapshot: Snapshot, published_at: str, client: ClickHouseHTTP) -> None:
    s3 = boto3.client("s3", endpoint_url=os.getenv("TRAINING_SNAPSHOT_S3_ENDPOINT"))
    root = f"{snapshot.prefix}/" if snapshot.prefix else ""
    history_key = f"{root}published/history/{snapshot.snapshot_id}.json"
    pointer = {
        "schema_version": 1,
        "snapshot_id": snapshot.snapshot_id,
        "manifest_key": snapshot.manifest_key,
        "manifest_sha256": snapshot.manifest_sha256,
        "published_at_utc": published_at,
    }
    body = json.dumps(pointer, sort_keys=True).encode("utf-8")
    s3.put_object(Bucket=snapshot.bucket, Key=history_key, Body=body, ContentType="application/json")
    _write_latest_pointer_if_current(snapshot, client, s3, body)


def _write_latest_pointer_if_current(snapshot: Snapshot, client: ClickHouseHTTP, s3: Any, body: bytes) -> None:
    current = client.execute(
        "SELECT snapshot_id, manifest_sha256 FROM application_mart_control.current_publication FORMAT TabSeparated"
    ).strip()
    if current == f"{snapshot.snapshot_id}\t{snapshot.manifest_sha256}":
        latest_key = f"{snapshot.prefix}/published/latest.json" if snapshot.prefix else "published/latest.json"
        s3.put_object(Bucket=snapshot.bucket, Key=latest_key, Body=body, ContentType="application/json")


def matches_warehouse_publication(pointer: dict, timestamp: str) -> bool:
    """Check a legacy pointer against the publisher's UTC ledger."""
    return ClickHouseHTTP().execute(
        "SELECT 1 FROM application_mart_control.publication_events "
        "WHERE snapshot_id = {snapshot_id:String} AND manifest_key = {manifest_key:String} "
        "AND manifest_sha256 = {manifest_sha256:String} "
        "AND published_at_utc = toDateTime64({published_at:String}, 3, 'UTC') LIMIT 1 FORMAT TabSeparated",
        parameters={
            "snapshot_id": pointer["snapshot_id"],
            "manifest_key": pointer["manifest_key"],
            "manifest_sha256": pointer["manifest_sha256"],
            "published_at": timestamp,
        },
    ).strip() == "1"


def publish_snapshot_pointers(snapshot: Snapshot) -> None:
    """Repair the latest pointer after a prior run committed history but failed late."""
    key = f"{snapshot.prefix}/published/history/{snapshot.snapshot_id}.json" if snapshot.prefix else f"published/history/{snapshot.snapshot_id}.json"
    s3 = boto3.client("s3", endpoint_url=os.getenv("TRAINING_SNAPSHOT_S3_ENDPOINT"))
    history = json.loads(_read_s3(s3, snapshot.bucket, key))
    if history.get("manifest_sha256") != snapshot.manifest_sha256:
        raise ValueError("published history checksum does not match the selected manifest")
    if (
        history.get("schema_version") != 1
        or history.get("snapshot_id") != snapshot.snapshot_id
        or immutable_manifest_key(history, snapshot.prefix) != snapshot.manifest_key
    ):
        raise ValueError("published history does not match the selected snapshot")
    timestamp = publication_time(history, verify_legacy=lambda raw: matches_warehouse_publication(history, raw))
    history["published_at_utc"] = timestamp.isoformat()
    _write_latest_pointer_if_current(snapshot, ClickHouseHTTP(), s3, json.dumps(history, sort_keys=True).encode())


def compare_publication_pointers(snapshot: Snapshot, client: ClickHouseHTTP) -> dict[str, Any]:
    """Operator check: the ClickHouse ledger (source of truth) against the S3 latest pointer, by snapshot id and digest.

    ``consistent`` is False when the pointer is missing or names another snapshot, which ``publish_snapshot_pointers`` repairs."""
    row = client.execute(
        "SELECT snapshot_id, manifest_sha256 FROM application_mart_control.current_publication FORMAT TabSeparated"
    ).strip()
    ledger_id, _, ledger_sha = row.partition("\t")
    s3 = boto3.client("s3", endpoint_url=os.getenv("TRAINING_SNAPSHOT_S3_ENDPOINT"))
    latest_key = f"{snapshot.prefix}/published/latest.json" if snapshot.prefix else "published/latest.json"
    try:
        pointer = json.loads(_read_s3(s3, snapshot.bucket, latest_key))
    except Exception:  # a missing or unreadable pointer is a finding, not a crash
        pointer = {}
    return {
        "clickhouse": {"snapshot_id": ledger_id, "manifest_sha256": ledger_sha},
        "s3": {"snapshot_id": pointer.get("snapshot_id"), "manifest_sha256": pointer.get("manifest_sha256")},
        "consistent": bool(ledger_id) and (ledger_id, ledger_sha) == (pointer.get("snapshot_id"), pointer.get("manifest_sha256")),
    }


def _push_publish_metric() -> None:
    endpoint = os.getenv("PUSHGATEWAY_URL")
    if not endpoint:
        return
    response = requests.put(
        f"{endpoint.rstrip('/')}/metrics/job/credit_warehouse",
        data=f"crs_warehouse_last_publish_timestamp_seconds {datetime.now().timestamp()}\n",
        headers={"Content-Type": "text/plain; version=0.0.4"},
        timeout=10,
    )
    response.raise_for_status()


def resolve_latest_snapshot() -> Snapshot:
    bucket = os.environ["TRAINING_SNAPSHOT_BUCKET"]
    prefix = os.environ.get("TRAINING_SNAPSHOT_PREFIX", "snapshots")
    endpoint = os.getenv("TRAINING_SNAPSHOT_S3_ENDPOINT")
    return load_snapshot(boto3.client("s3", endpoint_url=endpoint), bucket, prefix)


def run_dbt(snapshot: Snapshot) -> None:
    """Create a run-specific candidate database, then execute dbt build/tests."""
    client = ClickHouseHTTP()
    client.execute(f"CREATE DATABASE IF NOT EXISTS {_quote_identifier(snapshot.candidate_database)} ENGINE = Atomic")
    build_candidate(snapshot)


REPORTING_MARTS = (
    "mart_status_history_daily",
    "mart_decision_reporting_daily",
    "mart_decision_mix_daily",
    "mart_final_score_daily",
    "mart_override_matrix_daily",
    "mart_reason_codes_daily",
    "mart_review_outcomes_daily",
    "mart_challenger_swap_daily",
    "mart_challenger_agreement_daily",
)
MODEL_MONITORING_DDL = "ddl/model_monitoring.sql"


def model_monitoring_statements(project_dir: str | None = None) -> list[str]:
    """The idempotent DDL of the model_monitoring database, one statement per element."""
    root = project_dir or os.getenv("DBT_PROJECT_DIR", "/opt/ml_data_mart")
    with open(os.path.join(root, MODEL_MONITORING_DDL), encoding="utf-8") as handle:
        text = "\n".join(line for line in handle.read().splitlines() if not line.lstrip().startswith("--"))
    return [statement.strip() for statement in text.split(";") if statement.strip()]


def ensure_model_monitoring_schema(client: "ClickHouseHTTP") -> None:
    """mart_final_score_daily reads model_monitoring.model_score_bin_edges, so the tables must exist before dbt runs."""
    for statement in model_monitoring_statements():
        client.execute(statement)


def _reporting_table_uuid(client: ClickHouseHTTP, database: str, table: str) -> str:
    return client.execute(
        "SELECT uuid FROM system.tables WHERE database = {database:String} "
        "AND name = {table:String} FORMAT TabSeparated",
        parameters={"database": database, "table": table},
    ).strip()


def build_and_publish_reporting_marts(run_id: str, client: ClickHouseHTTP) -> str:
    """Build and test reporting tables in isolation, then atomically swap each table."""
    suffix = hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:12]
    candidate = f"application_mart_reporting_{suffix}"
    logger = logging.getLogger(__name__)
    client.execute("CREATE DATABASE IF NOT EXISTS application_mart_control ENGINE = Atomic")
    client.execute(
        "CREATE TABLE IF NOT EXISTS application_mart_control.reporting_swap_progress "
        "(run_id String, table_name String, candidate_uuid UUID, swapped_at Nullable(DateTime64(3, 'UTC')), "
        "status String) ENGINE = MergeTree ORDER BY (run_id, table_name)"
    )
    progress = client.execute(
        "SELECT table_name, candidate_uuid, max(status = 'swapped') "
        "FROM application_mart_control.reporting_swap_progress WHERE run_id = {run_id:String} "
        "GROUP BY table_name, candidate_uuid FORMAT TabSeparated",
        parameters={"run_id": run_id},
    )
    candidate_uuids = {}
    swapped = set()
    for row in progress.splitlines():
        table, candidate_uuid, published = row.split("\t")
        candidate_uuids[table] = candidate_uuid
        if published == "1":
            swapped.add(table)

    if not candidate_uuids:
        client.execute(f"CREATE DATABASE IF NOT EXISTS {_quote_identifier(candidate)} ENGINE = Atomic")
        ensure_model_monitoring_schema(client)

        env = os.environ.copy()
        env.update({
            "DBT_TARGET_DATABASE": candidate,
            "DBT_CLICKHOUSE_HOST": os.environ["CLICKHOUSE_HOST"],
        })
        project_dir = os.getenv("DBT_PROJECT_DIR", "/opt/ml_data_mart")
        subprocess.run(
            # Reviewed: argv is operator deploy config (DBT_EXECUTABLE), not request data; no shell.
            [  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args
                os.getenv("DBT_EXECUTABLE", "dbt"),
                "build",
                "--project-dir",
                project_dir,
                "--profiles-dir",
                project_dir,
                "--target",
                "gold",
                "--selector",
                "operational_reporting",
            ],
            check=True,
            env=env,
            timeout=int(os.getenv("DBT_TIMEOUT_SECONDS", "7200")),
        )

        # Validate every candidate and persist its UUID before the first swap. EXCHANGE and RENAME preserve UUIDs.
        for table in REPORTING_MARTS:
            candidate_uuid = _reporting_table_uuid(client, candidate, table)
            if not candidate_uuid:
                raise RuntimeError(f"validated dbt build did not create {candidate}.{table}")
            candidate_uuids[table] = candidate_uuid
        client.execute(
            "INSERT INTO application_mart_control.reporting_swap_progress "
            "(run_id, table_name, candidate_uuid, status) SETTINGS async_insert = 0 FORMAT JSONEachRow",
            "\n".join(
                json.dumps({"run_id": run_id, "table_name": table, "candidate_uuid": uuid, "status": "pending"})
                for table, uuid in candidate_uuids.items()
            ).encode(),
        )

    client.execute("CREATE DATABASE IF NOT EXISTS application_mart ENGINE = Atomic")
    for table in REPORTING_MARTS:
        if table in swapped:
            logger.info("Reporting table %s already swapped for run %s", table, run_id)
            continue

        swap_error = None
        outcome_unknown = False
        try:
            candidate_uuid = candidate_uuids[table]
            stable_uuid = _reporting_table_uuid(client, "application_mart", table)
            if stable_uuid == candidate_uuid:
                logger.info("Recovered completed reporting swap of %s for run %s", table, run_id)
            else:
                if _reporting_table_uuid(client, candidate, table) != candidate_uuid:
                    raise RuntimeError(f"validated candidate UUID {candidate_uuid} is missing for {candidate}.{table}")
                quoted_table = _quote_identifier(table)
                candidate_table = f"{_quote_identifier(candidate)}.{quoted_table}"
                stable_table = f"application_mart.{quoted_table}"
                statement = (
                    f"EXCHANGE TABLES {candidate_table} AND {stable_table}" if stable_uuid
                    else f"RENAME TABLE {candidate_table} TO {stable_table}"
                )
                try:
                    client.execute(statement)
                except Exception as exc:
                    swap_error = exc
                    outcome_unknown = True
                    stable_uuid = _reporting_table_uuid(client, "application_mart", table)
                    outcome_unknown = False
                    if stable_uuid != candidate_uuid:
                        raise

            swapped.add(table)
            client.execute(
                "INSERT INTO application_mart_control.reporting_swap_progress "
                "(run_id, table_name, candidate_uuid, swapped_at, status) "
                "SELECT {run_id:String}, {table:String}, {uuid:UUID}, now64(3, 'UTC'), 'swapped'",
                parameters={"run_id": run_id, "table": table, "uuid": candidate_uuid},
            )
            if swap_error is not None:
                raise swap_error  # fail loudly; the recorded progress lets the next run resume after this table
        except Exception as exc:
            completed = ", ".join(name for name in REPORTING_MARTS if name in swapped) or "none"
            pending = ", ".join(
                name for name in REPORTING_MARTS if name not in swapped and not (outcome_unknown and name == table)
            ) or "none"
            unknown = f". Swap outcome unknown for {table}" if outcome_unknown else ""
            raise RuntimeError(
                f"Reporting publication for run {run_id} failed at {table}. "
                f"Swapped: {completed}. Pending: {pending}{unknown}. {exc}"
            ) from exc
    return candidate



def main(argv: list[str] | None = None) -> int:
    """Operator command: ``python warehouse_refresh.py compare`` prints the ClickHouse ledger and the S3 pointer and exits 1
    when they name different snapshots. It reads only; ``publish_snapshot_pointers`` is the repair."""
    import sys

    args = sys.argv[1:] if argv is None else argv
    if args != ["compare"]:
        print("usage: warehouse_refresh.py compare", file=sys.stderr)
        return 2
    # Only the bucket and prefix are needed; reading the upstream latest.json would fail exactly when this check is wanted.
    location = SimpleNamespace(bucket=os.environ["TRAINING_SNAPSHOT_BUCKET"], prefix=os.environ.get("TRAINING_SNAPSHOT_PREFIX", "snapshots"))
    report = compare_publication_pointers(location, ClickHouseHTTP())
    print(json.dumps(report, sort_keys=True))
    return 0 if report["consistent"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
