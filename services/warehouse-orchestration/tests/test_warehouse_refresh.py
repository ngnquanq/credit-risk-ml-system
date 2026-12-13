import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

import warehouse_refresh
from retraining_logic import verify_labeled_csv, verify_published_manifest
from warehouse_refresh import REQUIRED_TABLES, load_snapshot, verify_payload


def test_dbt_selectors_match_the_models_and_reporting_publication():
    project = Path(__file__).resolve().parents[3] / "ml_data_mart"
    selectors = yaml.safe_load((project / "selectors.yml").read_text())["selectors"]
    definitions = {selector["name"]: selector["definition"] for selector in selectors}

    assert definitions["snapshot"] == "fqn:*"
    model_names = {path.stem for path in (project / "models").rglob("*.sql")}
    assert model_names
    selected = definitions["operational_reporting"]["union"]
    assert selected == [f"fqn:{model}" for model in warehouse_refresh.REPORTING_MARTS]
    assert {entry.removeprefix("fqn:") for entry in selected} <= model_names


def test_warehouse_builds_use_named_dbt_selectors(monkeypatch):
    snapshot = load_snapshot(FakeS3(snapshot_objects()), "bucket", "snapshots")
    run = Mock()
    monkeypatch.setenv("CLICKHOUSE_HOST", "clickhouse")
    monkeypatch.setattr(warehouse_refresh.subprocess, "run", run)
    monkeypatch.setattr(warehouse_refresh, "ensure_model_monitoring_schema", Mock())
    client = Mock()
    client.execute.side_effect = lambda sql, *args, **kwargs: (
        "00000000-0000-0000-0000-000000000001"
        if sql.startswith("SELECT uuid") and kwargs["parameters"]["database"] != "application_mart"
        else ""
    )

    warehouse_refresh.build_candidate(snapshot)
    warehouse_refresh.build_and_publish_reporting_marts("reporting-run", client)

    snapshot_call, reporting_call = run.call_args_list
    assert snapshot_call.args[0][-2:] == ["--selector", "snapshot"]
    assert reporting_call.args[0][-2:] == ["--selector", "operational_reporting"]


class FakeS3:
    def __init__(self, objects):
        self.objects = objects

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            error = KeyError(Key)
            error.response = {"Error": {"Code": "NoSuchKey"}}
            raise error
        return {"Body": FakeBody(self.objects[Key])}

    def put_object(self, Bucket, Key, Body, ContentType):
        self.objects[Key] = Body


class FakeBody:
    def __init__(self, data):
        self.data = data

    def read(self):
        return self.data


def snapshot_objects(snapshot_id="snap-001", training_rows=1):
    prefix = f"snapshots/{snapshot_id}/"
    table_entries = {}
    objects = {}
    for table in REQUIRED_TABLES:
        csv_bytes = (
            ("SK_ID_CURR,TARGET\n" + "".join(f"{i},{i % 2}\n" for i in range(training_rows))).encode()
            if table == "application_train" else b"SK_ID_CURR\n1\n"
        )
        key = f"{prefix}{table}.csv"
        objects[key] = csv_bytes
        table_entries[table] = {
            "key": key,
            "sha256": hashlib.sha256(csv_bytes).hexdigest(),
            "bytes": len(csv_bytes),
            "row_count": training_rows if table == "application_train" else 1,
            "format": "csv",
        }
    table_entries["application_train"]["checks"] = {
        "not_null": ["TARGET"],
        "unique": ["SK_ID_CURR"],
    }
    manifest = {
        "schema_version": 1,
        "snapshot_id": snapshot_id,
        "created_at_utc": "2026-11-30T00:00:00Z",
        "tables": table_entries,
    }
    manifest_bytes = json.dumps(manifest).encode()
    manifest_key = f"{prefix}manifest.json"
    objects[manifest_key] = manifest_bytes
    objects["snapshots/latest.json"] = json.dumps({
        "snapshot_id": snapshot_id,
        "manifest_key": manifest_key,
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
    }).encode()
    return objects


def test_warehouse_publication_passes_the_retraining_gate(monkeypatch):
    s3 = FakeS3(snapshot_objects(training_rows=100))
    snapshot = load_snapshot(s3, "bucket", "snapshots")
    monkeypatch.setattr(warehouse_refresh.boto3, "client", lambda *a, **kw: s3)
    monkeypatch.setattr(warehouse_refresh, "_push_publish_metric", lambda: None)
    client = _LedgerClient()
    warehouse_refresh.publish_candidate(snapshot, client)

    pointer = json.loads(s3.objects["snapshots/published/latest.json"])
    ledger_time = client.events[0][-1]
    assert pointer["published_at_utc"] == ledger_time.replace(" ", "T") + "+00:00"
    assert s3.objects["snapshots/published/latest.json"] == s3.objects["snapshots/published/history/snap-001.json"]
    checked, manifest = verify_published_manifest(pointer, s3.objects[snapshot.manifest_key], prefix="snapshots")
    assert checked["snapshot_id"] == snapshot.snapshot_id
    entry = manifest["tables"]["application_train"]
    assert verify_labeled_csv(s3.objects[entry["key"]], entry, required_features=())["positive_rows"] == 50


def test_legacy_publication_requires_matching_ledger_and_keeps_its_original_time(monkeypatch):
    objects = snapshot_objects(training_rows=100)
    s3 = FakeS3(objects)
    snapshot = load_snapshot(s3, "bucket", "snapshots")
    original_time = "2026-11-30 12:00:00.123"
    legacy = {**json.loads(objects["snapshots/latest.json"]), "schema_version": 1, "published_at_utc": original_time}
    history_key = "snapshots/published/history/snap-001.json"
    objects[history_key] = json.dumps(legacy).encode()
    ledger = Mock()
    ledger.execute.return_value = ""
    monkeypatch.setattr(warehouse_refresh, "ClickHouseHTTP", lambda: ledger)
    monkeypatch.setattr(warehouse_refresh.boto3, "client", lambda *a, **kw: s3)
    now = datetime(2026, 11, 30, 13, tzinfo=timezone.utc)

    def verify(raw):
        return warehouse_refresh.matches_warehouse_publication(legacy, raw)

    with pytest.raises(ValueError, match="timezone"):
        verify_published_manifest(legacy, objects[snapshot.manifest_key], prefix="snapshots", now=now)
    with pytest.raises(ValueError, match="publication ledger"):
        verify_published_manifest(legacy, objects[snapshot.manifest_key], prefix="snapshots", now=now, verify_legacy=verify)
    assert ledger.execute.call_args.kwargs["parameters"] == {
        "snapshot_id": snapshot.snapshot_id,
        "manifest_key": snapshot.manifest_key,
        "manifest_sha256": snapshot.manifest_sha256,
        "published_at": original_time,
    }
    ledger.execute.return_value = "1\n"
    verify_published_manifest(legacy, objects[snapshot.manifest_key], prefix="snapshots", now=now, verify_legacy=verify)
    with pytest.raises(ValueError, match="stale"):
        verify_published_manifest(
            legacy, objects[snapshot.manifest_key], prefix="snapshots",
            now=now + timedelta(days=15), verify_legacy=verify,
        )
    ledger.execute.side_effect = lambda sql, **kwargs: (
        f"{snapshot.snapshot_id}\t{snapshot.manifest_sha256}\n" if "current_publication" in sql else "1\n"
    )
    warehouse_refresh.publish_snapshot_pointers(snapshot)
    repaired = json.loads(objects["snapshots/published/latest.json"])
    assert repaired["published_at_utc"] == "2026-11-30T12:00:00.123000+00:00"
    assert json.loads(objects[history_key]) == legacy
    assert verify_published_manifest(repaired, objects[snapshot.manifest_key], prefix="snapshots", now=now)[0]


def test_warehouse_and_retraining_reject_alternate_manifest_filename():
    objects = snapshot_objects(training_rows=100)
    pointer = json.loads(objects["snapshots/latest.json"])
    manifest_body = objects[pointer["manifest_key"]]
    pointer["manifest_key"] = "snapshots/snap-001/alternate.json"
    objects[pointer["manifest_key"]] = manifest_body
    objects["snapshots/latest.json"] = json.dumps(pointer).encode()
    with pytest.raises(ValueError, match="named manifest.json"):
        load_snapshot(FakeS3(objects), "bucket", "snapshots")
    with pytest.raises(ValueError, match="named manifest.json"):
        verify_published_manifest({**pointer, "schema_version": 1}, manifest_body, prefix="snapshots")


def test_load_snapshot_verifies_immutable_manifest_and_required_contract():
    snapshot = load_snapshot(FakeS3(snapshot_objects()), "bucket", "snapshots")

    assert snapshot.snapshot_id == "snap-001"
    assert snapshot.staging_database.startswith("application_dwh_stage_snap_001_")
    assert snapshot.candidate_database.startswith("application_mart_v_snap_001_")
    assert snapshot.prefix == "snapshots"


def test_load_snapshot_rejects_manifest_outside_snapshot_prefix():
    objects = snapshot_objects()
    pointer = json.loads(objects["snapshots/latest.json"])
    pointer["manifest_key"] = "other/manifest.json"
    objects["snapshots/latest.json"] = json.dumps(pointer).encode()

    with pytest.raises(ValueError, match="inside the immutable snapshot prefix"):
        load_snapshot(FakeS3(objects), "bucket", "snapshots")


def test_load_snapshot_requires_labeled_training_checks():
    objects = snapshot_objects()
    manifest_key = "snapshots/snap-001/manifest.json"
    manifest = json.loads(objects[manifest_key])
    manifest["tables"]["application_train"]["checks"]["not_null"] = []
    manifest_bytes = json.dumps(manifest).encode()
    objects[manifest_key] = manifest_bytes
    objects["snapshots/latest.json"] = json.dumps({
        "snapshot_id": "snap-001",
        "manifest_key": manifest_key,
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
    }).encode()

    with pytest.raises(ValueError, match="TARGET not null"):
        load_snapshot(FakeS3(objects), "bucket", "snapshots")


def test_snapshot_id_cannot_be_reused_with_a_new_manifest_digest():
    objects = snapshot_objects()
    old_manifest_key = "snapshots/snap-001/manifest.json"
    old_digest = hashlib.sha256(objects[old_manifest_key]).hexdigest()
    history_key = "snapshots/published/history/snap-001.json"
    objects[history_key] = json.dumps({
        "manifest_key": old_manifest_key,
        "manifest_sha256": old_digest,
    }).encode()
    changed = json.loads(objects[old_manifest_key])
    changed["created_at_utc"] = "2026-11-30T01:00:00Z"
    changed_bytes = json.dumps(changed).encode()
    objects[old_manifest_key] = changed_bytes
    objects["snapshots/latest.json"] = json.dumps({
        "snapshot_id": "snap-001",
        "manifest_key": old_manifest_key,
        "manifest_sha256": hashlib.sha256(changed_bytes).hexdigest(),
    }).encode()

    with pytest.raises(ValueError, match="different manifest checksum"):
        load_snapshot(FakeS3(objects), "bucket", "snapshots")


def test_verify_payload_checks_both_hash_and_row_count():
    payload = b"SK_ID_CURR,TARGET\n1,0\n"
    entry = {"bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest(), "row_count": 1}

    assert verify_payload(payload, entry) == [{"SK_ID_CURR": "1", "TARGET": "0"}]
    with pytest.raises(ValueError, match="SHA-256"):
        verify_payload(payload, {**entry, "sha256": "0" * 64})
    with pytest.raises(ValueError, match="row count"):
        verify_payload(payload, {**entry, "row_count": 2})


class _LedgerClient:
    """Records ClickHouse writes; the current publication is the last inserted event."""

    def __init__(self):
        self.events = []
        self.fail_after_insert = False

    def execute(self, sql, data=None, *, parameters=None):
        if sql.startswith("INSERT INTO application_mart_control.publication_events"):
            self.events.append(data.decode().split("\t"))
            if self.fail_after_insert:
                raise RuntimeError("injected ledger failure")
            return ""
        if "FROM application_mart_control.current_publication" in sql:
            if self.events:
                snapshot_id, _, _, sha, _ = max(self.events, key=lambda event: event[-1])
                return f"{snapshot_id}\t{sha}\n"
        if sql.startswith("SELECT database_name") and parameters:
            events = [event for event in self.events if event[0] == parameters["snapshot_id"]]
            if events:
                return "\t".join(max(events, key=lambda event: event[-1])[1:]) + "\n"
        return ""


class _FailingS3(FakeS3):
    def __init__(self, objects, fail_on_put):
        super().__init__(objects)
        self.fail_on_put = fail_on_put
        self.puts = 0

    def put_object(self, Bucket, Key, Body, ContentType):
        super().put_object(Bucket, Key, Body, ContentType)
        self.puts += 1
        if self.puts == self.fail_on_put:
            raise RuntimeError("injected S3 failure")


@pytest.mark.parametrize("failed_write", ["ledger", "history", "latest"])
def test_retry_resumes_after_each_publication_write(monkeypatch, failed_write):
    s3 = _FailingS3(snapshot_objects(), {"history": 1, "latest": 2}.get(failed_write))
    snapshot = load_snapshot(s3, "bucket", "snapshots")
    client = _LedgerClient()
    client.fail_after_insert = failed_write == "ledger"
    monkeypatch.setattr(warehouse_refresh.boto3, "client", lambda *a, **kw: s3)
    monkeypatch.setattr(warehouse_refresh, "_push_publish_metric", lambda: None)
    monkeypatch.setattr(warehouse_refresh, "ClickHouseHTTP", lambda: client)
    with pytest.raises(RuntimeError, match="injected"):
        warehouse_refresh.publish_candidate(snapshot, client)
    assert len(client.events) == 1
    original_event = client.events[0]
    assert warehouse_refresh.compare_publication_pointers(snapshot, client)["consistent"] is (failed_write == "latest")
    client.fail_after_insert = False
    s3.fail_on_put = None
    retry = load_snapshot(s3, "bucket", "snapshots")
    if retry.published:
        warehouse_refresh.publish_snapshot_pointers(retry)
    else:
        warehouse_refresh.publish_candidate(retry, client)

    assert client.events == [original_event]
    assert warehouse_refresh.compare_publication_pointers(retry, client)["consistent"] is True
    for key in ("snapshots/published/history/snap-001.json", "snapshots/published/latest.json"):
        assert datetime.fromisoformat(json.loads(s3.objects[key])["published_at_utc"]) == (
            datetime.fromisoformat(original_event[-1]).replace(tzinfo=timezone.utc)
        )


def test_resolving_an_older_published_snapshot_preserves_the_newer_latest_pointer(monkeypatch):
    old_objects = snapshot_objects()
    s3 = FakeS3(old_objects.copy())
    client = _LedgerClient()
    clock = Mock(wraps=datetime)
    clock.now.side_effect = [datetime(2026, 11, day, tzinfo=timezone.utc) for day in (29, 30)]
    monkeypatch.setattr(warehouse_refresh, "datetime", clock)
    monkeypatch.setattr(warehouse_refresh.boto3, "client", lambda *a, **kw: s3)
    monkeypatch.setattr(warehouse_refresh, "_push_publish_metric", lambda: None)
    monkeypatch.setattr(warehouse_refresh, "ClickHouseHTTP", lambda: client)
    warehouse_refresh.publish_candidate(load_snapshot(s3, "bucket", "snapshots"), client)
    s3.objects.update(snapshot_objects(snapshot_id="snap-002"))
    newer_snapshot = load_snapshot(s3, "bucket", "snapshots")
    warehouse_refresh.publish_candidate(newer_snapshot, client)
    published_key = "snapshots/published/latest.json"
    newer_pointer = s3.objects[published_key]

    s3.objects["snapshots/latest.json"] = old_objects["snapshots/latest.json"]
    older_snapshot = load_snapshot(s3, "bucket", "snapshots")
    assert older_snapshot.published
    warehouse_refresh.publish_snapshot_pointers(older_snapshot)

    assert s3.objects[published_key] == newer_pointer
    assert len(client.events) == 2
    assert warehouse_refresh.compare_publication_pointers(newer_snapshot, client)["consistent"] is True


def test_compare_command_reports_and_sets_the_exit_code(monkeypatch, capsys):
    s3 = FakeS3(snapshot_objects(training_rows=100))
    snapshot = load_snapshot(s3, "bucket", "snapshots")
    client = _LedgerClient()
    monkeypatch.setattr(warehouse_refresh.boto3, "client", lambda *a, **kw: s3)
    monkeypatch.setattr(warehouse_refresh, "_push_publish_metric", lambda: None)
    def unreadable_upstream():
        raise AssertionError("compare must not need the upstream latest.json")

    monkeypatch.setattr(warehouse_refresh, "resolve_latest_snapshot", unreadable_upstream)
    monkeypatch.setenv("TRAINING_SNAPSHOT_BUCKET", "bucket")
    monkeypatch.setenv("TRAINING_SNAPSHOT_PREFIX", "snapshots")
    monkeypatch.setattr(warehouse_refresh, "ClickHouseHTTP", lambda: client)
    assert warehouse_refresh.main(["compare"]) == 1  # nothing published yet
    warehouse_refresh.publish_candidate(snapshot, client)
    assert warehouse_refresh.main(["compare"]) == 0
    assert '"consistent": true' in capsys.readouterr().out
    assert warehouse_refresh.main(["other"]) == 2
