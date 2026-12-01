from __future__ import annotations

import importlib.util
from datetime import datetime, timezone
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[3] / "ml_data_mart" / "scripts" / "decision_reporting_sync.py"
SPEC = importlib.util.spec_from_file_location("decision_reporting_sync", SCRIPT)
SYNC = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SYNC)


class Cursor:
    def __init__(self, rows):
        self.rows = rows
        self.result = []
        self.single = None
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, sql, params=None):
        self.statements.append((sql, params))
        if sql.startswith("SELECT COALESCE(MAX(source_record_id)"):
            self.single = (max((row[0] for row in self.rows), default=0),)
        elif sql.startswith("SELECT source_record_id"):
            after, high, limit = params
            self.result = [row for row in self.rows if after < row[0] <= high][:limit]

    def fetchone(self):
        return self.single

    def fetchall(self):
        return self.result


class Postgres:
    def __init__(self, rows):
        self.fake_cursor = Cursor(rows)
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return self.fake_cursor

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


class ClickHouse:
    def __init__(self, last_id):
        self.last_id = last_id
        self.inserted = []
        self.commands = []

    def command(self, sql):
        self.commands.append(sql)

    def query(self, _sql):
        return type("Result", (), {"result_rows": [(self.last_id,)]})()

    def insert(self, table, rows, *, column_names):
        assert table == SYNC.TABLE
        assert column_names == SYNC.COLUMNS
        self.inserted.extend(rows)


def reporting_row(id_: int):
    values = [
        id_, f"evt-{id_}", datetime(2026, 1, 1, tzinfo=timezone.utc), "automated",
        "approved", None, "low", "0.12", "risk-model", "v3", "abc123", "policy-2",
        "0.35", "higher_is_riskier", "control", "2026-01-01T00:00:00Z", "shadow-v2",
        "0.14", "low", "0.4", "higher_is_riskier", None, "available",
    ]
    assert len(values) == len(SYNC.SELECT_COLUMNS)
    return tuple(values)


def test_sync_allowlists_projected_scalars_and_converts_numeric_strings():
    pg = Postgres([reporting_row(i) for i in range(1, 4)])
    ch = ClickHouse(last_id=2)

    copied = SYNC.sync_decision_reporting_feed(pg, ch, overlap_rows=1, batch_size=2)

    assert copied == 2
    assert [row[0] for row in ch.inserted] == [2, 3]
    assert ch.inserted[0][7] == 0.12
    assert ch.inserted[0][12] == 0.35
    assert ch.inserted[0][17] == 0.14
    assert ch.inserted[0][19] == 0.4
    assert ch.commands == [SYNC.DDL]
    assert "application_key" not in SYNC.COLUMNS
    assert "recorded_by" not in SYNC.COLUMNS
    assert "reason_codes" not in SYNC.COLUMNS
    assert pg.commits == 1
    assert pg.rollbacks == 0


def test_full_scan_reconciles_behind_the_clickhouse_cursor():
    pg = Postgres([reporting_row(i) for i in range(1, 4)])
    ch = ClickHouse(last_id=100)

    copied = SYNC.sync_decision_reporting_feed(pg, ch, full_scan=True, batch_size=2)

    assert copied == 3
    assert [row[0] for row in ch.inserted] == [1, 2, 3]
