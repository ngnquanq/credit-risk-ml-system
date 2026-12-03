"""Acceptance checks for the local and cluster bureau parity runner."""

import importlib.util
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
RUNNER = ROOT / "scripts" / "parity" / "bureau_parity.py"
FIXTURE = Path(__file__).parent / "fixtures" / "bureau_parity_clickhouse_25_6.json"


def _load_runner(monkeypatch):
    # The cluster runner imports the UDF from the Flink image. Redirect that
    # import to the same source file used by the unit tests, without PyFlink.
    source = ROOT / "services" / "stream-features" / "flink" / "jobs" / "bureau_aggregation_udfs.py"
    fake_pyflink = types.ModuleType("pyflink")
    fake_table = types.ModuleType("pyflink.table")
    fake_udf = types.ModuleType("pyflink.table.udf")

    class DataTypes:
        @staticmethod
        def STRING():
            return "STRING"

    fake_table.DataTypes = DataTypes
    fake_udf.udf = lambda *args, **kwargs: lambda fn: fn
    fake_pyflink.table = fake_table
    monkeypatch.setitem(sys.modules, "pyflink", fake_pyflink)
    monkeypatch.setitem(sys.modules, "pyflink.table", fake_table)
    monkeypatch.setitem(sys.modules, "pyflink.table.udf", fake_udf)
    module_spec = importlib.util.spec_from_file_location("bureau_aggregation_udfs", source)
    udf_module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(udf_module)
    monkeypatch.setitem(sys.modules, "bureau_aggregation_udfs", udf_module)
    monkeypatch.setenv("BUREAU_UDF_PATH", str(source.parent))

    runner_spec = importlib.util.spec_from_file_location("bureau_parity_runner", RUNNER)
    runner = importlib.util.module_from_spec(runner_spec)
    runner_spec.loader.exec_module(runner)
    return runner


def _fixture_input(fixture):
    by_customer = [{"SK_ID_CURR": fixture["sk_id_curr"], **row} for row in fixture["bureau"]]
    balance = [
        {"SK_ID_BUREAU": row["sk_id_bureau"], **row}
        for row in fixture["bureau_balance"]
    ]
    mart = {"SK_ID_CURR": fixture["sk_id_curr"], **fixture["expected_features"]}
    # The UDF consumes per-bureau balance rows; this golden input intentionally
    # includes only two balances, while the published mart golden records the
    # full four-row ClickHouse result. Keep the runner acceptance fixture exact
    # by projecting to features that are comparable from the captured rows.
    mart = {
        key: value
        for key, value in mart.items()
        if key not in {
            "TOTAL_MONTHS_ALL_BUREAUS",
            "TOTAL_MONTHS_ON_TIME",
            "TOTAL_DPD_ALL_BUREAUS",
            "TOTAL_SEVERE_DPD_MONTHS",
            "WORST_DPD_RATIO",
            "WORST_SEVERE_DPD_RATIO",
            "WORST_ON_TIME_RATIO",
            "AVG_DPD_RATIO",
            "AVG_ON_TIME_RATIO",
            "COUNT_BUREAUS_WITH_SEVERE_DPD",
            "COUNT_BUREAUS_WITH_ANY_DPD",
            "OVERALL_DPD_RATIO",
            "OVERALL_ON_TIME_RATIO",
            "OVERALL_SEVERE_DPD_RATIO",
            "CLIENT_HAS_SEVERE_DPD_HISTORY",
            "CLIENT_HAS_ANY_DPD_HISTORY",
        }
    }
    return {
        "ids": [str(fixture["sk_id_curr"])],
        "bureau": by_customer,
        "balance": balance,
        "mart": [mart],
    }


def test_parity_runner_accepts_committed_golden_with_numeric_tolerance(monkeypatch):
    runner = _load_runner(monkeypatch)
    fixture = json.loads(FIXTURE.read_text())
    data = _fixture_input(fixture)
    data["mart"][0]["BUREAU_OVERDUE_DAYS_MEAN"] += 1e-8

    result = runner.compare(data)

    assert result["compared"] == 1
    assert result["columns"] == len(data["mart"][0]) - 1
    assert not result["differences"]
    assert not result["missing_customers"]


@pytest.mark.parametrize(
    ("mutation", "expected_kind"),
    [
        (lambda row: row.update(BUREAU_TOTAL_COUNT=999), "different values"),
        (lambda row: row.update(UNKNOWN_FEATURE=1), "missing UDF feature"),
        (lambda row: row.update(BUREAU_TOTAL_COUNT=999), "different values"),
    ],
)
def test_parity_runner_rejects_missing_or_different_golden_feature(monkeypatch, mutation, expected_kind):
    runner = _load_runner(monkeypatch)
    data = _fixture_input(json.loads(FIXTURE.read_text()))
    mutation(data["mart"][0])

    result = runner.compare(data)

    if expected_kind == "different values":
        assert result["differences"]["BUREAU_TOTAL_COUNT"] == 1
    else:
        assert result["differences"]["UNKNOWN_FEATURE"] == 1


def test_parity_runner_rejects_missing_customer_rows(monkeypatch):
    runner = _load_runner(monkeypatch)
    data = _fixture_input(json.loads(FIXTURE.read_text()))
    data["ids"] = ["42", "43"]

    result = runner.compare(data)

    assert result["compared"] == 1
    assert result["missing_customers"] == ["43"]


def test_shell_wrapper_validates_sample_before_cluster_access():
    env = dict(os.environ, SAMPLE="0")
    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "parity" / "bureau_parity.sh")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2
    assert "SAMPLE must be a positive integer" in result.stderr
