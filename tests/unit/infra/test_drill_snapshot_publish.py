"""Drill snapshot export and the one-off publish Job."""

import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts/lab" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sql = _load("drill_snapshot_sql")
publish = _load("publish_drill_snapshot")
reports = _load("publish_drill_reports")
FEATURES = ["EXT_SOURCE_3", "AMT_CREDIT", "BUREAU_DEBT_TO_CREDIT_RATIO", "POS_LATEST_MONTH", "PREV_REFUSAL_RATE"]


def test_sql_uses_the_given_features_in_order_and_the_right_marts():
    query = sql.build(FEATURES, 2)
    selected = query.split("FROM")[0]
    assert [selected.index(f"AS {f}") for f in FEATURES] == sorted(selected.index(f"AS {f}") for f in FEATURES)
    assert "b.BUREAU_DEBT_TO_CREDIT_RATIO" in query and "p.POS_LATEST_MONTH" in query and "v.PREV_REFUSAL_RATE" in query
    assert "a.EXT_SOURCE_3" in query and "% 1000 = 2" in query


def test_sql_rejects_a_feature_name_that_is_not_an_identifier():
    with pytest.raises(ValueError):
        sql.build(["A; DROP TABLE x"], 1)


NOW = datetime(2026, 12, 4, tzinfo=timezone.utc)


def test_manifest_declares_new_labels_only_for_a_drill_snapshot():
    plain = publish.manifest_for("s1", "snapshots/s1/application_train.csv", b"x\n", 1, NOW)
    marked = publish.manifest_for("s2", "snapshots/s2/application_train.csv", b"x\n", 1, NOW, "drill-1")
    assert "new_labels" not in plain
    assert marked["new_labels"]["drill_id"] == "drill-1" and "controlled test data" in marked["new_labels"]["note"]


def test_job_mounts_only_the_writer_secret_and_runs_unprivileged():
    doc = yaml.safe_load((ROOT / "platform/ml/training-data-storage/snapshot-writer/publish-job.yaml").read_text())
    container = doc["spec"]["template"]["spec"]["containers"][0]
    secrets = {e["valueFrom"]["secretKeyRef"]["name"] for e in container["env"] if "valueFrom" in e}
    assert secrets == {"snapshot-writer-credentials"}
    assert container["securityContext"]["readOnlyRootFilesystem"] and doc["metadata"]["namespace"] == "training-data"
    assert json.dumps(doc).count("root") == 0


def _report(**extra):
    return {"model_version": "1", "controlled_test_data": True, "window": {"to": "2026-12-03T10:00:00+00:00"}, **extra}


def test_controlled_reports_go_under_the_version_hash_and_must_be_marked():
    [(key, _)] = reports.keys_for("model-monitoring/reports/drill/", "1", [_report()])
    assert key == "model-monitoring/reports/drill/6b86b273ff34fce19d6b804e/20261203T100000Z.json"
    with pytest.raises(ValueError):
        reports.keys_for("p", "1", [{"model_version": "1", "window": {"to": "2026-12-03T10:00:00+00:00"}}])
    with pytest.raises(ValueError):
        reports.keys_for("p", "2", [_report()])
