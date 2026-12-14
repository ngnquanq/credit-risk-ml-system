"""A database that missed a migration is reported at startup (L1-08), not on the first query that needs the column."""

import pytest
from sqlalchemy import create_engine, text

from core import database
from core.database import missing_schema_objects
from infrastructure.persistence.models import sqlalchemy_models  # noqa: F401
from infrastructure.persistence.models.base import Base


def _engine():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return engine


def test_a_complete_schema_reports_nothing():
    with _engine().connect() as conn:
        assert missing_schema_objects(conn) == []


def test_a_missing_column_is_named():
    engine = _engine()
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE loan_applications DROP COLUMN branch_id"))
    with engine.connect() as conn:
        assert "loan_applications.branch_id" in missing_schema_objects(conn)


def test_a_missing_table_is_named():
    engine = _engine()
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE application_idempotency"))
    with engine.connect() as conn:
        assert "application_idempotency" in missing_schema_objects(conn)


class _FakeConn:
    def __init__(self, missing):
        self._missing = missing

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def run_sync(self, fn):
        return self._missing


class _FakeEngine:
    def __init__(self, missing):
        self._missing = missing

    def connect(self):
        return _FakeConn(self._missing)


@pytest.mark.asyncio
async def test_strict_mode_refuses_to_start_and_default_only_logs(monkeypatch):
    monkeypatch.setattr(database, "engine", _FakeEngine(["loan_applications.branch_id"]))
    assert await database.check_schema(strict=False) == ["loan_applications.branch_id"]
    with pytest.raises(RuntimeError, match="branch_id"):
        await database.check_schema(strict=True)


class _BrokenConn(_FakeConn):
    async def run_sync(self, fn):
        raise PermissionError("cannot reflect the catalog")


class _BrokenEngine:
    def connect(self):
        return _BrokenConn([])


@pytest.mark.asyncio
async def test_an_inspection_failure_never_blocks_a_non_strict_start(monkeypatch):
    monkeypatch.setattr(database, "engine", _BrokenEngine())
    assert await database.check_schema(strict=False) == []
    with pytest.raises(PermissionError):
        await database.check_schema(strict=True)


class _FakeInspector:
    def __init__(self, indexes):
        self._indexes = indexes

    def get_indexes(self, table):
        return [{"name": name, "unique": True} for name in self._indexes.get(table, [])]


def test_the_automated_decision_column_is_part_of_the_checked_schema():
    engine = _engine()
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE application_status_log DROP COLUMN automated_decision"))
    with engine.connect() as conn:
        assert "application_status_log.automated_decision" in missing_schema_objects(conn)


def test_a_missing_one_automated_decision_index_is_named():
    present = {"application_status_log"}
    assert database.missing_required_indexes(_FakeInspector({}), present) == [
        "application_status_log#uq_status_log_one_automated_decision"
    ]
    ok = _FakeInspector({"application_status_log": ["uq_status_log_one_automated_decision"]})
    assert database.missing_required_indexes(ok, present) == []


def test_a_same_named_index_that_is_not_unique_does_not_count():
    class NonUnique:
        def get_indexes(self, table):
            return [{"name": "uq_status_log_one_automated_decision", "unique": False}]

    assert database.missing_required_indexes(NonUnique(), {"application_status_log"}) == [
        "application_status_log#uq_status_log_one_automated_decision"
    ]
