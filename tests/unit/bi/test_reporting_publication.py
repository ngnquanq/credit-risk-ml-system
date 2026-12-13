from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest


MODULE_PATH = Path(__file__).resolve().parents[2] / ".." / "services" / "warehouse-orchestration" / "warehouse_refresh.py"
SPEC = importlib.util.spec_from_file_location("warehouse_refresh_for_bi_test", MODULE_PATH.resolve())
if importlib.util.find_spec("boto3") is None and "boto3" not in sys.modules:
    sys.modules["boto3"] = types.ModuleType("boto3")
WAREHOUSE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = WAREHOUSE
SPEC.loader.exec_module(WAREHOUSE)


MART_DIR = Path(__file__).resolve().parents[3] / "ml_data_mart"
NEW_TABLES = ("mart_decision_reporting_daily", "mart_decision_mix_daily", "mart_final_score_daily",
              "mart_override_matrix_daily", "mart_reason_codes_daily", "mart_review_outcomes_daily")


class ClickHouse:
    def __init__(self):
        self.statements = []

    def execute(self, sql):
        self.statements.append(sql)
        if "FROM system.tables" in sql and "application_mart_reporting_" in sql:
            return "1"
        if "FROM system.tables" in sql and "mart_status_history_daily" in sql:
            return "1"
        if "FROM system.tables" in sql and "database = 'application_mart' " in sql:
            return "0" if any(t in sql for t in NEW_TABLES) else "1"
        return ""


def test_reporting_tables_publish_only_after_candidate_dbt_build(monkeypatch):
    events = []
    client = ClickHouse()
    monkeypatch.setenv("CLICKHOUSE_HOST", "clickhouse")
    monkeypatch.setenv("DBT_PROJECT_DIR", str(MART_DIR))

    def run(command, *, check, env, timeout):
        events.append(("dbt", command, env["DBT_TARGET_DATABASE"]))
        assert check is True
        assert timeout > 0

    monkeypatch.setattr(WAREHOUSE.subprocess, "run", run)
    candidate = WAREHOUSE.build_and_publish_reporting_marts("scheduled__test", client)

    publish_statements = [s for s in client.statements if s.startswith(("EXCHANGE TABLES", "RENAME TABLE"))]
    assert len(publish_statements) == len(WAREHOUSE.REPORTING_MARTS)
    assert events[0][0] == "dbt"
    assert events[0][2] == candidate
    assert publish_statements[0].startswith("EXCHANGE TABLES")
    assert sum(s.startswith("RENAME TABLE") for s in publish_statements) == 6
    # the monitoring schema exists before dbt reads model_score_bin_edges
    assert any("model_monitoring.model_score_bin_edges" in s for s in client.statements)


def test_failed_candidate_build_never_publishes(monkeypatch):
    client = ClickHouse()
    monkeypatch.setenv("CLICKHOUSE_HOST", "clickhouse")
    monkeypatch.setenv("DBT_PROJECT_DIR", str(MART_DIR))

    def fail_build(*_args, **_kwargs):
        raise RuntimeError("dbt test failed")

    monkeypatch.setattr(WAREHOUSE.subprocess, "run", fail_build)
    with pytest.raises(RuntimeError, match="dbt test failed"):
        WAREHOUSE.build_and_publish_reporting_marts("scheduled__failure", client)

    assert not any(s.startswith(("EXCHANGE TABLES", "RENAME TABLE")) for s in client.statements)


def test_model_monitoring_ddl_is_idempotent_and_covers_the_contract():
    ddl = (Path(__file__).resolve().parents[3] / "ml_data_mart" / "ddl" / "model_monitoring.sql").read_text()
    statements = WAREHOUSE.model_monitoring_statements(str(Path(__file__).resolve().parents[3] / "ml_data_mart"))
    assert all(
        s.startswith(("CREATE DATABASE IF NOT EXISTS", "CREATE TABLE IF NOT EXISTS"))
        or ("ADD COLUMN IF NOT EXISTS" in s and s.startswith("ALTER TABLE model_monitoring."))
        for s in statements
    )
    for table in ("model_score_bin_edges", "model_stability_bins_daily", "model_monitoring_summary_daily",
                  "model_feature_stability_daily", "model_dev_gains", "model_dev_summary", "model_versions",
                  "reporting_thresholds", "sign_offs"):
        assert f"model_monitoring.{table} " in ddl
    assert "application_ref" not in ddl and "sk_id_curr" not in ddl.lower()


def test_a_missing_candidate_table_stops_before_any_table_is_swapped(monkeypatch):
    client = ClickHouse()
    missing = WAREHOUSE.REPORTING_MARTS[-1]
    original = client.execute

    def execute(sql):
        if "FROM system.tables" in sql and "application_mart_reporting_" in sql and f"name = '{missing}'" in sql:
            client.statements.append(sql)
            return "0"
        return original(sql)

    client.execute = execute
    monkeypatch.setenv("CLICKHOUSE_HOST", "clickhouse")
    monkeypatch.setenv("DBT_PROJECT_DIR", str(MART_DIR))
    monkeypatch.setattr(WAREHOUSE.subprocess, "run", lambda *a, **k: None)
    with pytest.raises(RuntimeError, match=missing):
        WAREHOUSE.build_and_publish_reporting_marts("scheduled__partial", client)
    assert not any(s.startswith(("EXCHANGE TABLES", "RENAME TABLE")) for s in client.statements)
