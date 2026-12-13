from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path
from uuid import UUID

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
        self.candidate_tables = {table: str(UUID(int=i)) for i, table in enumerate(WAREHOUSE.REPORTING_MARTS, 1)}
        self.stable_tables = {table: str(UUID(int=i + 100)) for i, table in enumerate(WAREHOUSE.REPORTING_MARTS)
                              if table not in NEW_TABLES}
        self.progress = []

    def execute(self, sql, data=None, *, parameters=None):
        self.statements.append(sql)
        if sql.startswith("SELECT table_name, candidate_uuid"):
            progress = {row["table_name"]: row for row in self.progress if row["run_id"] == parameters["run_id"]}
            return "\n".join(f"{table}\t{row['candidate_uuid']}\t{int(row['status'] == 'swapped')}"
                             for table, row in progress.items())
        if sql.startswith("INSERT INTO application_mart_control.reporting_swap_progress"):
            if data is not None:
                self.progress.extend(json.loads(row) for row in data.splitlines())
            else:
                assert "now64(3, 'UTC')" in sql
                self.progress.append({"run_id": parameters["run_id"], "table_name": parameters["table"],
                                      "candidate_uuid": parameters["uuid"], "status": "swapped"})
        if sql.startswith("SELECT uuid FROM system.tables"):
            tables = self.stable_tables if parameters["database"] == "application_mart" else self.candidate_tables
            return tables.get(parameters["table"], "")
        if sql.startswith(("EXCHANGE TABLES", "RENAME TABLE")):
            table = sql.split()[2].split(".")[1].strip("`")
            candidate_uuid = self.candidate_tables.pop(table)
            if sql.startswith("EXCHANGE TABLES"):
                self.candidate_tables[table] = self.stable_tables[table]
            self.stable_tables[table] = candidate_uuid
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
    del client.candidate_tables[missing]
    monkeypatch.setenv("CLICKHOUSE_HOST", "clickhouse")
    monkeypatch.setenv("DBT_PROJECT_DIR", str(MART_DIR))
    monkeypatch.setattr(WAREHOUSE.subprocess, "run", lambda *a, **k: None)
    with pytest.raises(RuntimeError, match=missing):
        WAREHOUSE.build_and_publish_reporting_marts("scheduled__partial", client)
    assert not any(s.startswith(("EXCHANGE TABLES", "RENAME TABLE")) for s in client.statements)


@pytest.mark.parametrize(("failure", "completed_count"), [("swap", 4), ("response", 5), ("progress insert", 5)])
def test_reporting_publication_resumes_after_fifth_swap_failure(monkeypatch, caplog, failure, completed_count):
    client = ClickHouse()
    run_id = "scheduled__retry"
    marts = WAREHOUSE.REPORTING_MARTS
    fifth = marts[4]
    client.stable_tables[fifth] = str(UUID(int=200))
    validated_tables = client.candidate_tables.copy()
    execute = client.execute
    builds = []
    monkeypatch.setenv("CLICKHOUSE_HOST", "clickhouse")
    monkeypatch.setenv("DBT_PROJECT_DIR", str(MART_DIR))
    monkeypatch.setattr(WAREHOUSE.subprocess, "run", lambda *a, **k: builds.append(k["env"]["DBT_TARGET_DATABASE"]))

    def fail(sql, data=None, *, parameters=None):
        fifth_swap = sql.startswith("EXCHANGE TABLES") and sql.endswith(f"application_mart.`{fifth}`")
        fifth_progress = sql.startswith("INSERT INTO application_mart_control.reporting_swap_progress") and (
            parameters and parameters.get("table") == fifth
        )
        if (failure == "swap" and fifth_swap) or (failure == "progress insert" and fifth_progress):
            raise RuntimeError("injected failure")
        result = execute(sql, data, parameters=parameters)
        if failure == "response" and fifth_swap:
            raise RuntimeError("injected failure")
        return result

    monkeypatch.setattr(client, "execute", fail)
    with pytest.raises(RuntimeError, match="injected failure") as error:
        WAREHOUSE.build_and_publish_reporting_marts(run_id, client)
    assert f"Swapped: {', '.join(marts[:completed_count])}." in str(error.value)
    assert f"Pending: {', '.join(marts[completed_count:])}." in str(error.value)
    recorded_count = 4 if failure == "progress insert" else completed_count
    assert [row["table_name"] for row in client.progress if row["status"] == "swapped"] == list(marts[:recorded_count])

    monkeypatch.setattr(client, "execute", execute)
    with caplog.at_level("INFO", logger=WAREHOUSE.__name__):
        candidate = WAREHOUSE.build_and_publish_reporting_marts(run_id, client)
    assert builds == [candidate]
    assert client.stable_tables == validated_tables
    assert sum(sql.startswith(("EXCHANGE TABLES", "RENAME TABLE")) for sql in client.statements) == len(marts)
    assert [row["table_name"] for row in client.progress if row["status"] == "swapped"] == list(marts)
    assert {row["run_id"] for row in client.progress} == {run_id}
    assert all(f"{table} already swapped for run {run_id}" in caplog.text for table in marts[:recorded_count])
    if failure == "progress insert":
        assert f"Recovered completed reporting swap of {fifth} for run {run_id}" in caplog.text
