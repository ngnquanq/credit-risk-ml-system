#!/usr/bin/env python3
"""Replay crypto-shredding erasures from the E13 audit chain onto a restored database (ADR-0027 §Risks).

A database backup taken before an erasure still contains the applicant's wrapped data-key tokens in
``applicant_identity``, unredacted free-text notes, and possibly surviving object-storage documents.
Before reopening traffic after restoring ``operations`` from backup, operators run this script against
the authoritative ``audit`` database:

    python scripts/ops/replay_erasures.py                 # dry-run (default): counts only, zero changes
    python scripts/ops/replay_erasures.py --apply         # shred every unapplied erasure in operations + storage

Properties:
  - Verifies the entire E13 ``audit_event`` hash chain first; refuses to run if tampered unless
    ``--skip-chain-verify`` is explicitly passed for break-glass recovery.
  - Idempotent: applications already carrying an ``erased_at`` tombstone with no remaining personal
    fields or unredacted notes are counted under ``already_erased`` and left untouched.
  - Unconditional on backup age: even if the older ``operations`` snapshot predates the final decision
    row or still holds a stale ``review_lease``, an ``allowed`` ``erasure`` event in the verified audit
    chain is authoritative and shreds the identity, redacts notes, clears any stale lease, and deletes
    any surviving identity documents in object storage.
  - Prints counts and timestamps only — never names, numbers, ciphertexts, or keys.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any, Iterable, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
API_SRC = REPO_ROOT / "services" / "loan-api" / "src"
for candidate in (str(API_SRC), str(REPO_ROOT / "libs"), str(REPO_ROOT / "contracts")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

from audit.chain import GENESIS_HASH, verify_chain  # noqa: E402
from erasure.service import DOCUMENT_COLUMNS, REDACTED, document_keys  # noqa: E402
from infrastructure.persistence.models.sqlalchemy_models import (  # noqa: E402
    ApplicantIdentity,
    ApplicationStatusLog,
    CaseNote,
    LoanApplication,
    ReviewLease,
)
from sqlalchemy import delete, select, text  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine  # noqa: E402


class ChainTamperedError(RuntimeError):
    """The E13 audit chain failed verification; refusing to trust erasure records."""


def _normalize_record_ts(value: Any) -> str:
    if isinstance(value, str):
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    elif isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    else:
        raise TypeError(f"Unsupported occurred_at value: {type(value)!r}")
    return dt.astimezone(timezone.utc).isoformat()


def _parse_json_maybe(value: Any) -> Any:
    if isinstance(value, str):
        return json.loads(value)
    return value


async def load_and_verify_audit_erasures(
    audit_engine: AsyncEngine,
    *,
    verify: bool = True,
) -> list[tuple[str, str]]:
    """Verify ``audit_event`` hash chain (if ``verify=True``) and return ``[(public_id, actor_sub), ...]``."""
    async with audit_engine.connect() as conn:
        result = await conn.execute(
            text(
                "SELECT id, prev_hash, hash, occurred_at, actor_sub, actor_realm, actor_roles, "
                "action, resource_type, resource_id, outcome, trace_id, details "
                "FROM audit_event ORDER BY id ASC"
            )
        )
        raw_rows = result.fetchall()

    chain_rows: list[tuple[int, bytes, bytes, dict]] = []
    erasures: dict[str, str] = {}
    for r in raw_rows:
        (row_id, prev_h, row_h, occurred_at, sub, realm, roles, action, rtype, rid, outcome, trace_id, details) = r
        parsed_roles = _parse_json_maybe(roles)
        parsed_details = _parse_json_maybe(details) or {}
        record = {
            "occurred_at": _normalize_record_ts(occurred_at),
            "actor_sub": sub,
            "actor_realm": realm,
            "actor_roles": list(parsed_roles) if isinstance(parsed_roles, (list, tuple)) else [],
            "action": action,
            "resource_type": rtype,
            "resource_id": rid,
            "outcome": outcome,
            "trace_id": trace_id,
            "details": parsed_details,
        }
        chain_rows.append((int(row_id), bytes(prev_h), bytes(row_h), record))
        if action == "erasure" and outcome == "allowed" and rtype == "application" and rid:
            erasures[str(rid)] = str(sub or "audit-replay")

    if verify:
        broken_id = verify_chain(chain_rows, GENESIS_HASH)
        if broken_id is not None:
            raise ChainTamperedError(f"Audit hash chain broken at id={broken_id}")

    return sorted(erasures.items())


def _identity_cleanly_erased(identity: Optional[ApplicantIdentity]) -> bool:
    if identity is None or identity.erased_at is None:
        return False
    return all(
        getattr(identity, col) is None
        for col in (
            "citizen_id_hmac",
            "full_name_enc",
            "citizen_id_enc",
            "phone_enc",
            "citizen_id_last3",
            "phone_last3",
            "key_id",
        )
    )


async def _needs_note_redaction(db: AsyncSession, sk_id_curr: str) -> bool:
    notes = (await db.execute(select(CaseNote).where(CaseNote.sk_id_curr == sk_id_curr))).scalars().all()
    if any(n.text != REDACTED for n in notes):
        return True
    logs = (
        await db.execute(select(ApplicationStatusLog).where(ApplicationStatusLog.sk_id_curr == sk_id_curr))
    ).scalars().all()
    return any(isinstance(r.event_metadata, dict) and r.event_metadata.get("note") not in (None, "", REDACTED) for r in logs)


async def replay_erasures(
    ops_engine: AsyncEngine,
    audit_engine: AsyncEngine,
    *,
    apply: bool = False,
    verify_audit_chain: bool = True,
    document_store: Any = None,
    require_drill_target: Optional[str] = None,
) -> dict[str, Any]:
    """Inspect or apply all authoritative audit erasures onto ``ops_engine``."""
    targets = await load_and_verify_audit_erasures(audit_engine, verify=verify_audit_chain)
    if require_drill_target:
        async with audit_engine.connect() as conn:
            result = await conn.execute(
                text(
                    "SELECT DISTINCT resource_id FROM audit_event "
                    "WHERE actor_sub = 'drill:ops-db-restore' AND action = 'erasure' "
                    "AND resource_type = 'application' AND outcome = 'allowed' "
                    "AND resource_id = :public_id"
                ),
                {"public_id": require_drill_target},
            )
            drill_ids = {str(row[0]) for row in result.fetchall()}
        if not drill_ids:
            raise SystemExit("refusing replay: authoritative audit has no matching allowed erasure event")
        if drill_ids != {require_drill_target}:
            raise SystemExit("refusing replay: authoritative audit target does not match requested fixture UUID")
        replay_ids = {public_id for public_id, _actor in targets}
        if not drill_ids.issubset(replay_ids):
            raise SystemExit("refusing replay: drill fixture event is not in the verified erasure set")
        async with ops_engine.connect() as conn:
            for public_id in drill_ids:
                ref = (
                    await conn.execute(
                        select(LoanApplication.sk_id_curr).where(LoanApplication.public_id == public_id)
                    )
                ).scalar_one_or_none()
                if ref is None or not str(ref).startswith("SYNTHETIC-"):
                    raise SystemExit("refusing replay: drill audit target is missing or not synthetic in restored DB")
    session_factory = async_sessionmaker(ops_engine, class_=AsyncSession, expire_on_commit=False)

    already_erased = 0
    needs_replay = 0
    replayed = 0
    missing_in_ops = 0
    documents_deleted = 0
    notes_redacted = 0

    async with session_factory() as db:
        for public_id, actor_sub in targets:
            app = (
                await db.execute(select(LoanApplication).where(LoanApplication.public_id == public_id))
            ).scalar_one_or_none()
            if app is None:
                missing_in_ops += 1
                continue

            ref = app.sk_id_curr
            identity = (
                await db.execute(select(ApplicantIdentity).where(ApplicantIdentity.customer_ref == ref))
            ).scalar_one_or_none()
            unredacted = await _needs_note_redaction(db, ref)
            keys = document_keys(app)

            if _identity_cleanly_erased(identity) and not unredacted and not keys:
                already_erased += 1
                continue

            needs_replay += 1
            if not apply:
                continue

            if document_store is not None:
                for key in keys:
                    await document_store.delete(key)
                    documents_deleted += 1
            for col in DOCUMENT_COLUMNS:
                if getattr(app, col, None):
                    setattr(app, col, None)

            await db.execute(delete(ReviewLease).where(ReviewLease.sk_id_curr == ref))
            now = datetime.now(timezone.utc)
            replay_actor = f"replay:{actor_sub}"[:64]
            if identity is not None:
                identity.citizen_id_hmac = None
                identity.full_name_enc = None
                identity.citizen_id_enc = None
                identity.phone_enc = None
                identity.citizen_id_last3 = None
                identity.phone_last3 = None
                identity.key_id = None
                identity.erased_at = identity.erased_at or now
                identity.erased_by = identity.erased_by or replay_actor
            else:
                db.add(ApplicantIdentity(customer_ref=ref, erased_at=now, erased_by=replay_actor))

            notes = (await db.execute(select(CaseNote).where(CaseNote.sk_id_curr == ref))).scalars().all()
            for note in notes:
                if note.text != REDACTED:
                    note.text = REDACTED
                    notes_redacted += 1

            logs = (
                await db.execute(select(ApplicationStatusLog).where(ApplicationStatusLog.sk_id_curr == ref))
            ).scalars().all()
            for row in logs:
                meta = row.event_metadata
                if isinstance(meta, dict) and meta.get("note") not in (None, "", REDACTED):
                    row.event_metadata = {**meta, "note": REDACTED}
                    notes_redacted += 1

            await db.commit()
            replayed += 1

    return {
        "mode": "apply" if apply else "dry_run",
        "audit_chain_verified": verify_audit_chain,
        "audit_erasures": len(targets),
        "already_erased": already_erased,
        "needs_replay": needs_replay,
        "replayed": replayed,
        "missing_in_ops_db": missing_in_ops,
        "documents_deleted": documents_deleted,
        "notes_redacted": notes_redacted,
    }


def _async_dsn(dsn: str) -> str:
    if dsn.startswith("postgresql://"):
        return dsn.replace("postgresql://", "postgresql+asyncpg://", 1)
    return dsn


async def _cli_async(args: argparse.Namespace) -> int:
    ops_dsn = args.ops_dsn or os.getenv("DATABASE_URL")
    audit_dsn = args.audit_dsn or os.getenv("AUDIT_DB_DSN") or os.getenv("APP_AUDIT_DATABASE_URL")
    if not ops_dsn or not audit_dsn:
        raise SystemExit("Both --ops-dsn (or DATABASE_URL) and --audit-dsn (or AUDIT_DB_DSN) are required")

    ops_engine = create_async_engine(_async_dsn(ops_dsn))
    audit_engine = create_async_engine(_async_dsn(audit_dsn))
    store = None
    if args.apply and not args.no_storage:
        from entrypoints.api.dependencies import _document_store

        store = _document_store()
    try:
        summary = await replay_erasures(
            ops_engine,
            audit_engine,
            apply=args.apply,
            verify_audit_chain=not args.skip_chain_verify,
            document_store=store,
            require_drill_target=args.require_drill_target,
        )
    finally:
        await ops_engine.dispose()
        await audit_engine.dispose()
    print(json.dumps(summary, sort_keys=True))
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Replay E13 audit erasures onto a restored operations database.")
    ap.add_argument("--ops-dsn", help="SQLAlchemy/Postgres DSN for the restored operations database")
    ap.add_argument("--audit-dsn", help="SQLAlchemy/Postgres DSN for the authoritative audit database")
    ap.add_argument("--apply", action="store_true", help="Execute shredding (default is dry-run)")
    ap.add_argument("--no-storage", action="store_true", help="Skip object-storage document deletion")
    ap.add_argument("--skip-chain-verify", action="store_true", help="Break-glass: skip full E13 hash-chain check")
    ap.add_argument(
        "--require-drill-target",
        metavar="PUBLIC_UUID",
        help="require this exact verified ops-db-restore event linked to a synthetic restored applicant",
    )
    args = ap.parse_args(argv)
    if args.require_drill_target:
        try:
            args.require_drill_target = str(__import__("uuid").UUID(args.require_drill_target))
        except ValueError:
            ap.error("--require-drill-target must be a valid UUID")
    try:
        return asyncio.run(_cli_async(args))
    except ChainTamperedError as exc:
        print(json.dumps({"error": "audit_chain_tampered", "detail": str(exc)}), file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
