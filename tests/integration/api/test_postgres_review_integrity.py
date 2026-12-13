"""Race the HTTP review decision and Kafka recorder on separate PostgreSQL transactions."""

import asyncio
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from decisions.recorder import DecisionRecorder
from decisions.status_log import PostgresStatusLogWriter, RecordResult, REVIEW_LOCK_NAMESPACE
from infrastructure.persistence.models.sqlalchemy_models import LoanApplication, ReviewLease

SCHEMA = Path(__file__).resolve().parents[3] / "services/loan-api/schema"


async def _wait_for_blocked_lock(database, namespace, count=1):
    import psycopg

    async with await psycopg.AsyncConnection.connect(**database, autocommit=True) as observer:
        async with asyncio.timeout(5):
            while True:
                cursor = await observer.execute(
                    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = %s::oid AND NOT granted",
                    (str(namespace),),
                )
                if (await cursor.fetchone())[0] >= count:
                    return
                await asyncio.sleep(0.01)


@pytest.mark.parametrize("leases_enabled", [False, True])
@pytest.mark.parametrize("human_first", [False, True])
async def test_review_and_late_score_preserve_final_status_and_queue(
    postgres_database, test_app, api_client, act_as, monkeypatch, leases_enabled, human_first,
):
    import psycopg

    from core.database import get_db
    from entrypoints.api.main import settings

    pytest.importorskip("asyncpg")
    db = postgres_database
    engine = create_async_engine(URL.create(
        "postgresql+asyncpg", username=db["user"], password=db["password"],
        database=db["dbname"], query={"host": str(db["host"])},
    ))
    try:
        async with engine.begin() as setup:
            tables = [LoanApplication.__table__, ReviewLease.__table__]
            await setup.run_sync(lambda conn: LoanApplication.metadata.create_all(conn, tables=tables))
        with psycopg.connect(**db) as setup:
            for migration in ("002_", "003_", "007_"):
                setup.execute(next(SCHEMA.glob(f"{migration}*.sql")).read_text())
            # Pause the first transaction immediately before its INSERT, after it has taken the review lock.
            pause_when = "NEW.event_id LIKE 'review:%'" if human_first else "NEW.event_id = 'late' AND NEW.automated_decision IS NULL"
            setup.execute(f"""
                CREATE FUNCTION pause_first_review_write() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF {pause_when} THEN PERFORM pg_advisory_xact_lock(0, 1); END IF;
                    RETURN NEW;
                END; $$;
                CREATE TRIGGER pause_first_review_write BEFORE INSERT ON application_status_log
                FOR EACH ROW EXECUTE FUNCTION pause_first_review_write();
            """)

        sessions = async_sessionmaker(engine, expire_on_commit=False)

        async def get_test_db():
            async with sessions() as session:
                yield session

        monkeypatch.setitem(test_app.dependency_overrides, get_db, get_test_db)
        monkeypatch.setattr(settings, "review_leases_enabled", leases_enabled)
        async with sessions() as session:
            app = LoanApplication(
                sk_id_curr="case-1", birth_date=date(1990, 1, 1), amt_income_total=100000, amt_credit=50000,
                channel="self", applicant_sub="applicant", created_by_sub="applicant",
            )
            session.add(app)
            await session.commit()
        public_id = str(app.public_id)
        recorder = DecisionRecorder(PostgresStatusLogWriter(lambda: psycopg.connect(**db)))
        assert recorder.handle_timeout({"sk_id_curr": "case-1"}) is RecordResult.INSERTED

        act_as("reviewer", "staff", {"underwriter"})
        if leases_enabled:
            claim = await api_client.post(f"/api/v1/reviews/{public_id}/claim")
            assert claim.is_success
        assert [row["application_id"] for row in (await api_client.get("/api/v1/reviews")).json()] == [public_id]
        decision_path = f"/api/v1/reviews/{public_id}/decision"
        decision_body = {
            "outcome": "approved", "reason_code": "INCOME_VERIFIED", "reason": "Payslips confirm the income",
        }
        human = api_client.post(decision_path, json=decision_body)
        late = asyncio.to_thread(recorder.handle_decision, {
            "event_id": "late", "sk_id_curr": "case-1", "status": "rejected", "score": 0.8,
        })
        first, second = (human, late) if human_first else (late, human)
        with psycopg.connect(**db) as blocker:
            blocker.execute("SELECT pg_advisory_xact_lock(0, 1)")
            tasks = [asyncio.create_task(first)]
            try:
                await _wait_for_blocked_lock(db, 0)
                tasks.append(asyncio.create_task(second))
                await _wait_for_blocked_lock(db, REVIEW_LOCK_NAMESPACE)
                if human_first:
                    tasks.append(asyncio.create_task(api_client.post(decision_path, json=decision_body)))
                    await _wait_for_blocked_lock(db, REVIEW_LOCK_NAMESPACE, count=2)
            finally:
                blocker.commit()
                if len(tasks) == 1:
                    second.close()
                results = await asyncio.wait_for(asyncio.gather(*tasks), timeout=5)

        review, attachment = results[:2] if human_first else results[::-1]
        assert review.status_code == 201
        assert attachment is (RecordResult.ALREADY_DECIDED if human_first else RecordResult.SCORE_ATTACHED)
        retry = results[2] if human_first else await api_client.post(decision_path, json=decision_body)
        assert retry.status_code == 403
        queue = await api_client.get("/api/v1/reviews")
        assert queue.status_code == 200 and queue.json() == []
        act_as("applicant", "customers", {"applicant"})
        response = await api_client.get(f"/api/v1/applications/{public_id}/status")
        assert response.status_code == 200 and response.json()["status"] == "approved"
        with psycopg.connect(**db) as conn:
            rows = conn.execute("SELECT status, event_id FROM application_status_log ORDER BY id").fetchall()
        assert [row[0] for row in rows] == ["manual_review"] * (1 if human_first else 2) + ["approved"]
        act_as("auditor", "staff", {"auditor"})
        trace = await api_client.get("/api/v1/audit", params={"resource": f"application:{public_id}"})
        assert trace.status_code == 200
        (committed,) = [event for event in trace.json()["events"] if event["action"] == "review_recorded"]
        assert committed["details"]["event_id"] == rows[-1][1]
    finally:
        await engine.dispose()
