from __future__ import annotations

import importlib.util
from datetime import datetime, timezone
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[3] / "ml_data_mart" / "scripts" / "status_history_sync.py"
SPEC = importlib.util.spec_from_file_location("status_history_sync", SCRIPT)
SYNC = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SYNC)


class FakeCursor:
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
        normalized_sql = sql.lstrip()
        if normalized_sql.startswith("SELECT COALESCE(MAX(id)"):
            self.single = (max((row[0] for row in self.rows), default=0),)
        elif normalized_sql.startswith("SELECT id, event_id"):
            after, high, limit = params
            self.result = [row for row in self.rows if after < row[0] <= high][:limit]
        else:
            self.result = []

    def fetchone(self):
        return self.single

    def fetchall(self):
        return self.result


class FakePostgres:
    def __init__(self, rows):
        self.fake_cursor = FakeCursor(rows)
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return self.fake_cursor

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


class FakeClickHouse:
    def __init__(self, last_id):
        self.last_id = last_id
        self.inserted = []

    def query(self, _sql):
        return type("Result", (), {"result_rows": [(self.last_id,)]})()

    def insert(self, table, rows, *, column_names):
        assert table == SYNC.TABLE
        assert column_names == SYNC.COLUMNS
        self.inserted.extend(rows)


def status_row(id_: int):
    return (
        id_,
        f"evt-{id_}",
        f"application-{id_}",
        "submitted",
        datetime(2026, 1, 1, tzinfo=timezone.utc),
        "api-service",
        {"reason": "synthetic"},
    )


def test_incremental_sync_replays_overlap_and_batches_idempotently():
    pg = FakePostgres([status_row(i) for i in range(1, 13)])
    ch = FakeClickHouse(last_id=10)

    copied = SYNC.sync_status_history(pg, ch, overlap_rows=3, batch_size=2)

    assert copied == 5
    assert [row[0] for row in ch.inserted] == [8, 9, 10, 11, 12]
    assert len(ch.inserted) == len(set(row[0] for row in ch.inserted))
    assert pg.commits == 1
    assert pg.rollbacks == 0
    assert pg.fake_cursor.statements[0][0] == "SET TRANSACTION READ ONLY"
    assert pg.fake_cursor.statements[1][0].startswith("SELECT COALESCE(MAX(id)")
    assert ch.inserted[0][6] == '{"reason":"synthetic"}'


def test_full_scan_reconciles_source_ids_behind_the_incremental_cursor():
    pg = FakePostgres([status_row(i) for i in range(1, 4)])
    ch = FakeClickHouse(last_id=100)

    copied = SYNC.sync_status_history(pg, ch, overlap_rows=2, batch_size=2, full_scan=True)

    assert copied == 3
    assert [row[0] for row in ch.inserted] == [1, 2, 3]
