from __future__ import annotations

import importlib.util
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "ml_data_mart" / "scripts" / "decision_reporting_sync.py"
SPEC = importlib.util.spec_from_file_location("decision_reporting_sync", SCRIPT)
SYNC = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SYNC)


class Cursor:
    def __init__(self, rows):
        self.rows = rows
        self.result = []
        self.single = None
        self.statements = []
        self.missing = set()  # columns the role cannot see
        self.absent = set()  # columns the view does not have at all

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, sql, params=None):
        self.statements.append((sql, params))
        if sql.startswith("SELECT column_name FROM information_schema.columns"):
            self.result = [(name,) for name in SYNC.SELECT_COLUMNS if name not in self.missing]
        elif sql.startswith("SELECT a.attname FROM pg_attribute"):
            self.result = [(name,) for name in SYNC.SELECT_COLUMNS if name not in self.absent]
        elif sql.startswith("SELECT COALESCE(MAX(source_record_id)"):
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
        "staff", ["score_band", "free text that is far too long " * 5, 7], "score_band", None,
        "0.25", "0.35", "thick", "0.8333", ["bureau", "free text that is far too long " * 5],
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
    assert ch.inserted[0][SYNC.SELECT_COLUMNS.index("approve_below")] == 0.25
    assert ch.inserted[0][SYNC.SELECT_COLUMNS.index("reject_above")] == 0.35
    assert ch.commands == [SYNC.DDL, *SYNC.ADD_COLUMNS]
    assert ch.inserted[0][SYNC.SELECT_COLUMNS.index("reason_code_list")] == ["score_band"]
    assert ch.inserted[0][SYNC.SELECT_COLUMNS.index("feature_coverage")] == 0.8333
    assert ch.inserted[0][SYNC.SELECT_COLUMNS.index("bureau_segment")] == "thick"
    assert ch.inserted[0][SYNC.SELECT_COLUMNS.index("missing_groups")] == ["bureau"]
    assert "application_key" not in SYNC.COLUMNS
    assert "recorded_by" not in SYNC.COLUMNS
    assert "reason_code_list" in SYNC.COLUMNS and "primary_reason" in SYNC.COLUMNS
    assert "reviewer" not in SYNC.COLUMNS and "reasons" not in SYNC.COLUMNS
    assert pg.commits == 1
    assert pg.rollbacks == 0


def test_full_scan_reconciles_behind_the_clickhouse_cursor():
    pg = Postgres([reporting_row(i) for i in range(1, 4)])
    ch = ClickHouse(last_id=100)

    copied = SYNC.sync_decision_reporting_feed(pg, ch, full_scan=True, batch_size=2)

    assert copied == 3
    assert [row[0] for row in ch.inserted] == [1, 2, 3]


def test_source_without_new_columns_is_synced_with_nulls():
    pg = Postgres([reporting_row(1)])
    pg.fake_cursor.missing = {"reason_code_list", "primary_reason", "channel", "application_ref"}
    pg.fake_cursor.absent = set(pg.fake_cursor.missing)
    select_list = SYNC._select_list(pg.fake_cursor)
    assert "NULL::text[] AS reason_code_list" in select_list
    assert "NULL::text AS primary_reason" in select_list
    assert SYNC._reason_codes(None) == []


def test_a_column_that_exists_without_a_grant_is_refused_not_synced_as_null():
    pg = Postgres([reporting_row(1)])
    pg.fake_cursor.missing = {"primary_reason"}  # exists in the view, but the reader role cannot select it
    with pytest.raises(RuntimeError, match="primary_reason"):
        SYNC._select_list(pg.fake_cursor)


def test_documented_column_grant_covers_every_sync_column():
    """The reader role is chosen per environment, so no migration can name it; the grant lives in the data-warehouse
    README. This test keeps that documented grant in step with SELECT_COLUMNS. It does not prove a database holds it:
    the sync itself refuses to run when a column exists without the grant."""
    schema = ROOT / "services/loan-api/schema"
    grant_sources = [
        schema / "013_decision_reporting_reason_codes.sql",
        schema / "014_reporting_feed_refs.sql",
        schema / "016_review_outcomes.sql",
        schema / "017_file_coverage.sql",
        ROOT / "platform/analytics/data-warehouse/README.md",
    ]
    grant = re.compile(
        r"^[ \t]*GRANT\s+SELECT\s*\(([^)]+)\)\s+ON\s+(?:TABLE\s+)?"
        r"(?:public\.)?decision_reporting_feed\s+TO\s+\S+",
        re.IGNORECASE | re.MULTILINE,
    )
    granted = {
        column.strip().lower()
        for path in grant_sources
        for columns in grant.findall(path.read_text(encoding="utf-8"))
        for column in columns.split(",")
    }
    assert set(SYNC.SELECT_COLUMNS) <= granted
