"""Unit tests for scripts/ops/replay_erasures.py (ADR-0027 post-restore crypto-shredding replay)."""

from datetime import date, datetime, timezone
import importlib.util
import json
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from audit.chain import GENESIS_HASH, chain_hash
from infrastructure.persistence.models.base import Base
from infrastructure.persistence.models.sqlalchemy_models import (
    ApplicantIdentity,
    ApplicationStatusLog,
    CaseNote,
    LoanApplication,
    ReviewLease,
)

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location("replay_erasures", ROOT / "scripts" / "ops" / "replay_erasures.py")
mod = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(mod)


@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(type_, compiler, **kw):
    return compiler.visit_JSON(type_, **kw)


class _FakeDocStore:
    def __init__(self):
        self.deleted: list[str] = []

    async def delete(self, key: str) -> None:
        self.deleted.append(key)


async def _setup_engines():
    ops = create_async_engine("sqlite+aiosqlite:///:memory:")
    aud = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with ops.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with aud.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE audit_event ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "occurred_at TEXT NOT NULL, "
                "actor_sub TEXT NOT NULL, "
                "actor_realm TEXT NOT NULL, "
                "actor_roles TEXT NOT NULL, "
                "action TEXT NOT NULL, "
                "resource_type TEXT NOT NULL, "
                "resource_id TEXT NOT NULL, "
                "outcome TEXT NOT NULL, "
                "trace_id TEXT, "
                "details TEXT NOT NULL, "
                "prev_hash BLOB NOT NULL, "
                "hash BLOB NOT NULL)"
            )
        )
    return ops, aud


async def _append_audit(
    aud_engine,
    *,
    action: str,
    resource_id: str,
    outcome: str = "allowed",
    tamper: bool = False,
    drill: bool = False,
):
    async with aud_engine.begin() as conn:
        prev_row = (await conn.execute(text("SELECT hash FROM audit_event ORDER BY id DESC LIMIT 1"))).fetchone()
        prev_hash = bytes(prev_row[0]) if prev_row else GENESIS_HASH
        ts = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc).isoformat()
        record = {
            "occurred_at": ts,
            "actor_sub": "drill:ops-db-restore" if drill else "admin-1",
            "actor_realm": "staff",
            "actor_roles": ["admin"],
            "action": action,
            "resource_type": "application",
            "resource_id": resource_id,
            "outcome": outcome,
            "trace_id": None,
            "details": {"already_erased": False},
        }
        digest = b"\xff" * 32 if tamper else chain_hash(prev_hash, record)
        await conn.execute(
            text(
                "INSERT INTO audit_event (occurred_at, actor_sub, actor_realm, actor_roles, action, "
                "resource_type, resource_id, outcome, trace_id, details, prev_hash, hash) "
                "VALUES (:occurred_at, :actor_sub, :actor_realm, :actor_roles, :action, "
                ":resource_type, :resource_id, :outcome, :trace_id, :details, :prev_hash, :hash)"
            ),
            {
                **record,
                "actor_roles": json.dumps(record["actor_roles"]),
                "details": json.dumps(record["details"]),
                "prev_hash": prev_hash,
                "hash": digest,
            },
        )


async def test_replay_erasures_dry_run_apply_and_idempotency():
    ops, aud = await _setup_engines()
    sf = async_sessionmaker(ops, class_=AsyncSession, expire_on_commit=False)
    pub_id = "11111111-2222-3333-4444-555555555555"

    # Simulate an older backup taken while the application still held PII, a note, a lease, and a document
    async with sf() as db:
        db.add(
            LoanApplication(
                sk_id_curr="100501",
                public_id=pub_id,
                birth_date=date(1990, 5, 1),
                amt_income_total=150_000,
                amt_credit=300_000,
                document_id_2="tag/identity/doc_1.jpg",
            )
        )
        db.add(
            ApplicantIdentity(
                customer_ref="100501",
                citizen_id_hmac="h1:abcdef",
                full_name_enc="v1.k1.n.dek.n.ct_name",
                citizen_id_enc="v1.k1.n.dek.n.ct_id",
                phone_enc="v1.k1.n.dek.n.ct_phone",
                citizen_id_last3="123",
                phone_last3="789",
                key_id="k1",
            )
        )
        db.add(CaseNote(sk_id_curr="100501", kind="note", text="Applicant called from 0909...", author_sub="off-1"))
        db.add(
            ApplicationStatusLog(
                sk_id_curr="100501",
                status="manual_review",
                created_by="decision-recorder",
                event_metadata={"note": "PII mention in override note"},
            )
        )
        db.add(
            ReviewLease(
                sk_id_curr="100501",
                reviewer_sub="uw-1",
                expires_at=datetime(2026, 12, 5, tzinfo=timezone.utc),
            )
        )
        await db.commit()

    await _append_audit(aud, action="erasure", resource_id=pub_id, outcome="allowed")
    await _append_audit(aud, action="erasure", resource_id="denied-id", outcome="denied")
    store = _FakeDocStore()

    try:
        # 1. Dry-run changes nothing
        dry = await mod.replay_erasures(ops, aud, apply=False, document_store=store)
        assert dry["audit_erasures"] == 1
        assert dry["needs_replay"] == 1 and dry["replayed"] == 0
        assert store.deleted == []

        # 2. Apply shreds identity, redacts notes, deletes document, removes stale lease
        applied = await mod.replay_erasures(ops, aud, apply=True, document_store=store)
        assert applied["replayed"] == 1
        assert applied["documents_deleted"] == 1
        assert applied["notes_redacted"] == 2
        assert store.deleted == ["tag/identity/doc_1.jpg"]

        async with sf() as db:
            ident = (await db.execute(text("SELECT full_name_enc, citizen_id_hmac, erased_at FROM applicant_identity WHERE customer_ref='100501'"))).one()
            assert ident[0] is None and ident[1] is None and ident[2] is not None
            note_txt = (await db.execute(text("SELECT text FROM case_note WHERE sk_id_curr='100501'"))).scalar_one()
            assert note_txt == "[erased]"
            lease_cnt = (await db.execute(text("SELECT count(*) FROM review_lease WHERE sk_id_curr='100501'"))).scalar_one()
            assert lease_cnt == 0

        # 3. Second run is idempotent
        second = await mod.replay_erasures(ops, aud, apply=True, document_store=store)
        assert second["already_erased"] == 1 and second["needs_replay"] == 0 and second["replayed"] == 0
    finally:
        await ops.dispose()
        await aud.dispose()


async def test_replay_erasures_refuses_tampered_audit_chain():
    ops, aud = await _setup_engines()
    await _append_audit(aud, action="erasure", resource_id="11111111-2222-3333-4444-555555555555", tamper=True)
    try:
        with pytest.raises(mod.ChainTamperedError):
            await mod.replay_erasures(ops, aud, apply=True)
    finally:
        await ops.dispose()
        await aud.dispose()


async def test_replay_requires_matching_synthetic_drill_event_when_requested():
    ops, aud = await _setup_engines()
    pub_id = "11111111-2222-3333-4444-555555555555"
    sf = async_sessionmaker(ops, class_=AsyncSession, expire_on_commit=False)
    async with sf() as db:
        db.add(
            LoanApplication(
                sk_id_curr="SYNTHETIC-ERASURE-DRILL-1",
                public_id=pub_id,
                birth_date=date(1990, 5, 1),
                amt_income_total=150_000,
                amt_credit=300_000,
            )
        )
        await db.commit()
    try:
        with pytest.raises(SystemExit, match="no matching allowed erasure event"):
            await mod.replay_erasures(ops, aud, apply=True, require_drill_target=pub_id)

        await _append_audit(aud, action="erasure", resource_id=pub_id, drill=True)
        applied = await mod.replay_erasures(ops, aud, apply=True, require_drill_target=pub_id)
        assert applied["audit_chain_verified"] is True
        assert applied["replayed"] == 1

        wrong_ops, wrong_aud = await _setup_engines()
        try:
            async with async_sessionmaker(wrong_ops, class_=AsyncSession, expire_on_commit=False)() as db:
                db.add(
                    LoanApplication(
                        sk_id_curr="100501",
                        public_id=pub_id,
                        birth_date=date(1990, 5, 1),
                        amt_income_total=150_000,
                        amt_credit=300_000,
                    )
                )
                await db.commit()
            await _append_audit(wrong_aud, action="erasure", resource_id=pub_id, drill=True)
            with pytest.raises(SystemExit, match="missing or not synthetic"):
                await mod.replay_erasures(wrong_ops, wrong_aud, apply=True, require_drill_target=pub_id)
        finally:
            await wrong_ops.dispose()
            await wrong_aud.dispose()
    finally:
        await ops.dispose()
        await aud.dispose()
