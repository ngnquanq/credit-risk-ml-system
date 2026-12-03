#!/usr/bin/env python3
"""Re-wrap applicant PII data keys under the active KEK, and optionally recompute the HMAC blind index.

Envelope encryption makes rotation cheap: each stored token holds its own data key wrapped by a KEK. This
job unwraps that data key with the key named in the token and wraps it again with the ACTIVE key. The
encrypted value is not decrypted or re-encrypted; its nonce and ciphertext stay byte for byte the same.

    scripts/ops/rewrap_pii.py                       # dry run (default): counts per key id, nothing changes
    scripts/ops/rewrap_pii.py --apply               # re-wrap every token not on the active key
    scripts/ops/rewrap_pii.py --apply --recompute-hmac   # also move citizen_id_hmac to the active HMAC key

Properties:
  - Idempotent and resumable: only tokens off the active key are touched, so a second run (or a run after
    an interruption) does the remainder. ``--after-id`` skips rows already passed; ``--max-rows`` bounds a run.
  - One database transaction per batch; each row is updated only if it still holds the tokens that were read
    (a concurrent change is counted as a conflict and left for the next run).
  - Output holds counts, key ids and row numbers only. No token, key, name, citizen id or phone is printed.
  - The run (counts, key ids, start, end) is appended to the audit trail when APP_AUDIT_DATABASE_URL is set,
    and is always printed to stdout as one JSON line.
  - ``safe_to_remove`` lists key ids that no stored token uses any more: they can leave APP_PII_KEKS,
    APP_PII_LEGACY_KEKS or APP_PII_KMS_KEYS (and ``h1``-style ids the HMAC keyring) after a full apply run.

Needs the same environment as the API (APP_PII_*, APP_OPS_DB_* , AWS_* for KMS). Run it in the API image.
Exit status: 0 done, 2 some rows could not be processed, 4 the audit record could not be written.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import logging
import sys
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

REPO_ROOT = Path(__file__).resolve().parents[2]
FIELDS = (("full_name", "full_name_enc"), ("citizen_id", "citizen_id_enc"), ("phone", "phone_enc"))
_log = logging.getLogger("rewrap_pii")


class Store(Protocol):
    async def fetch(self, after_id: int, limit: int) -> list[dict]:
        """Rows with id > after_id in id order: id, key_id, citizen_id_hmac and the three *_enc columns."""
        ...

    async def apply(self, changes: list[tuple[dict, dict]]) -> set[int]:
        """One transaction. Each change is (row as read, new column values); a row that no longer matches
        what was read is skipped. Returns the ids of the rows that were updated."""
        ...


class SqlStore:
    """applicant_identity through SQLAlchemy Core (async engine, Postgres in production)."""

    _COLUMNS = "id, key_id, citizen_id_hmac, full_name_enc, citizen_id_enc, phone_enc"

    def __init__(self, engine):
        self._engine = engine

    async def fetch(self, after_id: int, limit: int) -> list[dict]:
        from sqlalchemy import text

        async with self._engine.connect() as conn:
            rows = await conn.execute(
                # Reviewed: interpolated names are code constants (fixed column list), every value is a bound parameter.
                text(f"SELECT {self._COLUMNS} FROM applicant_identity WHERE id > :a AND erased_at IS NULL ORDER BY id LIMIT :n"),  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
                {"a": after_id, "n": limit},
            )
            return [dict(r._mapping) for r in rows]

    async def apply(self, changes: list[tuple[dict, dict]]) -> set[int]:
        from sqlalchemy import text

        updated: set[int] = set()
        async with self._engine.begin() as conn:
            for old, new in changes:
                sets = ", ".join(f"{col} = :n_{col}" for col in new)
                result = await conn.execute(
                    # Reviewed: interpolated names are code constants (fixed column list), every value is a bound parameter.
                    text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
                        f"UPDATE applicant_identity SET {sets} WHERE id = :id AND key_id = :o_key_id "
                        "AND citizen_id_hmac = :o_citizen_id_hmac AND full_name_enc = :o_full_name_enc "
                        "AND citizen_id_enc = :o_citizen_id_enc AND phone_enc = :o_phone_enc"
                    ),
                    {
                        "id": old["id"],
                        **{f"n_{col}": value for col, value in new.items()},
                        **{f"o_{col}": old[col] for col in
                           ("key_id", "citizen_id_hmac", "full_name_enc", "citizen_id_enc", "phone_enc")},
                    },
                )
                if result.rowcount:
                    updated.add(old["id"])
        return updated


@dataclass
class Report:
    run_id: str
    mode: str
    operator: str
    active_key_id: str
    active_hmac_id: str
    started_at: str
    finished_at: str = ""
    recompute_hmac: bool = False
    rows_scanned: int = 0
    last_id: int = 0
    tokens_before: Counter = field(default_factory=Counter)
    tokens_after: Counter = field(default_factory=Counter)
    hmac_before: Counter = field(default_factory=Counter)
    hmac_after: Counter = field(default_factory=Counter)
    rows_to_change: int = 0
    rows_rewrapped: int = 0
    hmac_recomputed: int = 0
    conflicts: int = 0
    failed_rows: list[int] = field(default_factory=list)
    safe_to_remove: list[str] = field(default_factory=list)
    safe_to_remove_hmac: list[str] = field(default_factory=list)
    complete: bool = False

    def as_dict(self) -> dict[str, Any]:
        out = {k: v for k, v in self.__dict__.items()}
        for key in ("tokens_before", "tokens_after", "hmac_before", "hmac_after"):
            out[key] = dict(sorted(out[key].items()))
        out["failed_rows"] = self.failed_rows[:50]
        out["failed_row_count"] = len(self.failed_rows)
        return out


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _kid(token: str) -> str:
    parts = token.split(".")
    return parts[1] if len(parts) > 1 else "?"


async def _call(cipher, fn, *args):
    return await asyncio.to_thread(fn, *args) if cipher.is_remote else fn(*args)


async def run(cipher, store: Store, *, apply: bool = False, recompute_hmac: bool = False, batch_size: int = 200,
              after_id: int = 0, max_rows: int | None = None, operator: str = "") -> Report:
    """Scan applicant_identity in id order; with ``apply`` re-wrap tokens off the active key (and optionally
    recompute the blind index). Resumable by ``after_id``; safe to run repeatedly."""
    report = Report(
        run_id=uuid.uuid4().hex[:12], mode="apply" if apply else "dry-run", operator=operator,
        active_key_id=cipher.active_key_id, active_hmac_id=cipher.active_hmac_id, started_at=_now(),
        recompute_hmac=recompute_hmac, last_id=after_id,
    )
    cursor = after_id
    while max_rows is None or report.rows_scanned < max_rows:
        limit = batch_size if max_rows is None else min(batch_size, max_rows - report.rows_scanned)
        rows = await store.fetch(cursor, limit)
        if not rows:
            report.complete = True
            break
        changes: list[tuple[dict, dict]] = []
        for row in rows:
            cursor = row["id"]
            report.rows_scanned += 1
            ids = [_kid(row[col]) for _, col in FIELDS]
            report.tokens_before.update(ids)
            hmac_id = cipher.hmac_id_of(row["citizen_id_hmac"])
            report.hmac_before[hmac_id] += 1
            new: dict[str, str] = {}
            ok = True
            if any(i != cipher.active_key_id for i in ids) or row["key_id"] != cipher.active_key_id:
                report.rows_to_change += 1
                if apply:
                    try:
                        for fld, col in FIELDS:
                            new[col] = (row[col] if _kid(row[col]) == cipher.active_key_id
                                        else await _call(cipher, cipher.rewrap, fld, row[col]))
                        new["key_id"] = cipher.active_key_id
                    except Exception as exc:  # unknown key, bad tag, KMS error: skip the row, keep going
                        ok = False
                        report.failed_rows.append(row["id"])
                        _log.warning("row %s not re-wrapped: %s", row["id"], type(exc).__name__)
            if recompute_hmac and hmac_id != cipher.active_hmac_id and (not apply or ok):
                if apply:
                    try:
                        citizen_id = await _call(cipher, cipher.decrypt, "citizen_id", row["citizen_id_enc"])
                        new["citizen_id_hmac"] = cipher.citizen_id_hmac(citizen_id)
                    except Exception as exc:
                        ok = False
                        if row["id"] not in report.failed_rows:
                            report.failed_rows.append(row["id"])
                        _log.warning("row %s blind index not recomputed: %s", row["id"], type(exc).__name__)
            if apply and ok and new:
                changes.append((row, new))
            # Final state of this row if nothing else happens; corrected below when an update lands.
            report.tokens_after.update(ids)
            report.hmac_after[hmac_id] += 1
        report.last_id = cursor
        if apply and changes:
            landed = await store.apply(changes)
            for old, new in changes:
                if old["id"] not in landed:
                    report.conflicts += 1
                    continue
                for _, col in FIELDS:
                    if col in new:
                        report.tokens_after[_kid(old[col])] -= 1
                        report.tokens_after[_kid(new[col])] += 1
                if "key_id" in new:
                    report.rows_rewrapped += 1
                if "citizen_id_hmac" in new:
                    report.hmac_recomputed += 1
                    report.hmac_after[cipher.hmac_id_of(old["citizen_id_hmac"])] -= 1
                    report.hmac_after[cipher.hmac_id_of(new["citizen_id_hmac"])] += 1
        _log.info("checkpoint after_id=%d rows=%d", report.last_id, report.rows_scanned)
    report.tokens_after = Counter({k: v for k, v in report.tokens_after.items() if v > 0})
    report.hmac_after = Counter({k: v for k, v in report.hmac_after.items() if v > 0})
    report.finished_at = _now()
    # Only a scan from the start to the end (no resume offset, no row cap, no conflicts or failures) proves a key
    # is unused; anything else leaves the list empty rather than guess.
    full_scan = report.complete and after_id == 0 and not report.failed_rows and report.conflicts == 0
    final = report.tokens_after if apply else report.tokens_before
    if full_scan and (apply or not report.rows_to_change):
        report.safe_to_remove = sorted(k for k in _known_ids(cipher) if final.get(k, 0) == 0
                                       and k != cipher.active_key_id)
    final_hmac = report.hmac_after if apply else report.hmac_before
    if full_scan and recompute_hmac and (apply or all(k == cipher.active_hmac_id for k in final_hmac)):
        report.safe_to_remove_hmac = sorted(k for k in cipher.hmac_ids() if final_hmac.get(k, 0) == 0
                                            and k != cipher.active_hmac_id)
    return report


def _known_ids(cipher) -> set[str]:
    return set(cipher.wrapper_key_ids())


async def record_in_audit(report: Report, audit_url: str) -> None:
    """Append the run to the hash-chained audit trail: key ids and counts only (O4).

    ``pii_rewrap`` records the KEK run; when the run moved blind indexes to another HMAC key, a second event
    ``hmac_key_version_change`` records the key ids involved (never a key).
    """
    from audit.key_events import key_operation_event, record_key_operation

    summary = {k: v for k, v in report.as_dict().items() if k not in {"operator"}}
    actor = f"ops:{report.operator}"
    outcome = "error" if report.failed_rows else "allowed"
    events = [key_operation_event(
        "pii_rewrap", actor=actor, key_ids={report.active_key_id, *report.tokens_before, *report.tokens_after},
        outcome=outcome, resource_id=report.run_id, status=report.mode,
        # 'reason' and 'status' are common detail keys; the JSON holds counts and ids only.
        reason=json.dumps(summary, sort_keys=True, separators=(",", ":")))]
    if report.recompute_hmac and report.hmac_recomputed:
        events.append(key_operation_event(
            "hmac_key_version_change", actor=actor, resource_id=report.run_id, outcome=outcome, status=report.mode,
            key_ids={report.active_hmac_id, *report.hmac_before, *report.hmac_after},
            counts={"recomputed": report.hmac_recomputed}))
    for event in events:
        await record_key_operation(audit_url, event)


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--apply", action="store_true", help="write changes (default is a dry run)")
    p.add_argument("--recompute-hmac", action="store_true",
                   help="move citizen_id_hmac to the active HMAC key (decrypts the citizen id in memory)")
    p.add_argument("--batch-size", type=int, default=200)
    p.add_argument("--after-id", type=int, default=0, help="resume: skip rows with id <= this")
    p.add_argument("--max-rows", type=int, default=None, help="stop after scanning this many rows")
    return p


async def _main(args) -> int:
    sys.path.insert(0, str(REPO_ROOT / "services" / "loan-api" / "src"))
    from core.config import settings
    from identity import build_pii_cipher
    from sqlalchemy.ext.asyncio import create_async_engine

    cipher = build_pii_cipher(settings)
    engine = create_async_engine(settings.database_url)
    try:
        report = await run(
            cipher, SqlStore(engine), apply=args.apply, recompute_hmac=args.recompute_hmac,
            batch_size=args.batch_size, after_id=args.after_id, max_rows=args.max_rows,
            operator=getpass.getuser(),
        )
    finally:
        await engine.dispose()
    print(json.dumps(report.as_dict(), sort_keys=True))
    code = 2 if report.failed_rows else 0
    if settings.audit_database_url is not None:
        try:
            await record_in_audit(report, settings.audit_database_url.get_secret_value())
        except Exception as exc:
            print(f"audit record not written: {type(exc).__name__}", file=sys.stderr)
            code = code or 4
    return code


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(message)s")
    return asyncio.run(_main(_parser().parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
