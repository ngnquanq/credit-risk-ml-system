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


class ClickHouse:
    def __init__(self):
        self.statements = []

    def execute(self, sql):
        self.statements.append(sql)
        if "FROM system.tables" in sql and "application_mart_reporting_" in sql:
            return "1"
        if "FROM system.tables" in sql and "mart_status_history_daily" in sql:
            return "1"
        if "FROM system.tables" in sql and "mart_decision_reporting_daily" in sql:
            return "0"
        return ""


def test_reporting_tables_publish_only_after_candidate_dbt_build(monkeypatch):
    events = []
    client = ClickHouse()
    monkeypatch.setenv("CLICKHOUSE_HOST", "clickhouse")

    def run(command, *, check, env, timeout):
        events.append(("dbt", command, env["DBT_TARGET_DATABASE"]))
        assert check is True
        assert timeout > 0

    monkeypatch.setattr(WAREHOUSE.subprocess, "run", run)
    candidate = WAREHOUSE.build_and_publish_reporting_marts("scheduled__test", client)

    publish_statements = [s for s in client.statements if s.startswith(("EXCHANGE TABLES", "RENAME TABLE"))]
    assert len(publish_statements) == 2
    assert events[0][0] == "dbt"
    assert events[0][2] == candidate
    assert publish_statements[0].startswith("EXCHANGE TABLES")
    assert publish_statements[1].startswith("RENAME TABLE")


def test_failed_candidate_build_never_publishes(monkeypatch):
    client = ClickHouse()
    monkeypatch.setenv("CLICKHOUSE_HOST", "clickhouse")

    def fail_build(*_args, **_kwargs):
        raise RuntimeError("dbt test failed")

    monkeypatch.setattr(WAREHOUSE.subprocess, "run", fail_build)
    with pytest.raises(RuntimeError, match="dbt test failed"):
        WAREHOUSE.build_and_publish_reporting_marts("scheduled__failure", client)

    assert not any(s.startswith(("EXCHANGE TABLES", "RENAME TABLE")) for s in client.statements)
