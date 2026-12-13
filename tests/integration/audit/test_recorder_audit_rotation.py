"""Verify recorder events survive initial audit setup and a writer credential change."""

import asyncio
from pathlib import Path

import pytest
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import create_async_engine

from audit.verify_job import _rows, verify_chain
from audit.writer import PostgresAuditWriter
from decisions.audit_hook import make_audit_hook
from decisions.recorder import DecisionRecorder
from decisions.status_log import InMemoryStatusLogWriter, RecordResult

AUDIT_SCHEMA = Path(__file__).resolve().parents[3] / "services/loan-api/schema/audit"


def test_fresh_recorder_writes_a_durable_audit_event_after_setup_and_rotation(postgres_database):
    import psycopg
    from psycopg import sql

    pytest.importorskip("asyncpg")
    with psycopg.connect(**postgres_database, autocommit=True) as admin:
        for migration in sorted(AUDIT_SCHEMA.glob("*.sql")):
            admin.execute(migration.read_text())

        for event_id, password in (("first-decision", "test-writer-initial"), ("second-decision", "test-writer-rotated")):
            admin.execute(sql.SQL("ALTER ROLE audit_writer PASSWORD {}").format(sql.Literal(password)))
            url = URL.create(
                "postgresql+asyncpg", username="audit_writer", password=password, database=postgres_database["dbname"],
                query={"host": postgres_database["host"]},
            )
            engine = create_async_engine(url)
            with asyncio.Runner() as runner:
                hook = make_audit_hook(PostgresAuditWriter(engine), lambda _: "public-case", runner.run)
                try:
                    recorder = DecisionRecorder(InMemoryStatusLogWriter(), audit=hook)
                    assert recorder.handle_decision({
                        "event_id": event_id, "sk_id_curr": "internal-case", "status": "approved",
                    }) is RecordResult.INSERTED
                finally:
                    runner.run(engine.dispose())

    with psycopg.connect(**postgres_database) as reader, reader.cursor() as cursor:
        assert verify_chain(_rows(cursor, 1)) is None
        events = cursor.execute(
            "SELECT details->>'event_id' FROM audit_event "
            "WHERE actor_sub = 'decision-recorder' AND resource_id = 'public-case' ORDER BY id"
        ).fetchall()
        assert events == [("first-decision",), ("second-decision",)]
