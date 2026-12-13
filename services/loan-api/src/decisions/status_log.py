"""Status log port and adapters (E5).

The decision recorder writes at most one ``application_status_log`` row per event and at most one
automated decision per application. Event idempotency comes from the partial unique index on
``event_id`` (migration 003): a replayed event inserts nothing and is a duplicate. The first
automated decision wins through the partial unique index on ``sk_id_curr`` (migration 007): a later
decision for the same application, from a re-score or a timeout, inserts nothing and is reported
as ``ALREADY_DECIDED``.

A manual review decision is never overridden by a later score (E5). When the first automated decision is
``manual_review`` (policy band, readiness timeout or scoring dead letter), a later model score is stored as a
non-automated ``manual_review`` row that carries the score for the reviewer (``SCORE_ATTACHED``). The status the
applicant and the review queue see does not change.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol


class RecordResult(str, Enum):
    INSERTED = "INSERTED"
    DUPLICATE = "DUPLICATE"
    ALREADY_DECIDED = "ALREADY_DECIDED"
    UNKNOWN_APPLICATION = "UNKNOWN_APPLICATION"
    SCORE_ATTACHED = "SCORE_ATTACHED"


ALLOWED_STATUSES = frozenset({"approved", "rejected", "manual_review"})
# PostgreSQL two-key advisory locks use a separate key space from one-key locks.
REVIEW_LOCK_NAMESPACE = 17001


@dataclass(frozen=True)
class StatusRow:
    event_id: str
    sk_id_curr: str
    status: str
    created_by: str
    metadata: dict = field(default_factory=dict)
    automated_decision: bool = True

    def __post_init__(self) -> None:
        if self.status not in ALLOWED_STATUSES:
            raise ValueError(f"Decision status must be one of {sorted(ALLOWED_STATUSES)}, got {self.status!r}")
        if not self.event_id:
            raise ValueError("event_id is required for idempotent writes")


class StatusLogWriter(Protocol):
    def insert_once(self, row: StatusRow) -> RecordResult: ...

    def attach_in_review(self, row: StatusRow) -> RecordResult:
        """Insert an attachment only while the automated referral is still in review."""
        ...

    def seconds_since_submission(self, sk_id_curr: str) -> float | None:
        """Seconds from the application's submission to now (the SLO's submit-to-decision time), or None when unknown."""
        ...


class InMemoryStatusLogWriter:
    """Test adapter with the same idempotency and foreign-key behaviour as PostgreSQL."""

    def __init__(self, known_applications: set[str] | None = None):
        self.rows: list[StatusRow] = []
        self._event_ids: set[str] = set()
        self._decided: set[str] = set()
        self.known_applications = known_applications

    def automated_status(self, sk_id_curr: str) -> str | None:
        for row in self.rows:
            if row.sk_id_curr == sk_id_curr and row.automated_decision:
                return row.status
        return None

    def latest_disposition(self, sk_id_curr: str) -> str | None:
        found = [r.status for r in self.rows if r.sk_id_curr == sk_id_curr]
        return found[-1] if found else None

    def attach_in_review(self, row: StatusRow) -> RecordResult:
        if self.automated_status(row.sk_id_curr) != "manual_review" or self.latest_disposition(row.sk_id_curr) != "manual_review":
            return RecordResult.ALREADY_DECIDED
        return self.insert_once(row)

    def seconds_since_submission(self, sk_id_curr: str) -> float | None:
        return None

    def insert_once(self, row: StatusRow) -> RecordResult:
        if self.known_applications is not None and row.sk_id_curr not in self.known_applications:
            return RecordResult.UNKNOWN_APPLICATION
        if row.event_id in self._event_ids:
            return RecordResult.DUPLICATE
        if row.automated_decision and row.sk_id_curr in self._decided:
            return RecordResult.ALREADY_DECIDED
        self._event_ids.add(row.event_id)
        if row.automated_decision:
            self._decided.add(row.sk_id_curr)
        self.rows.append(row)
        return RecordResult.INSERTED


class PostgresStatusLogWriter:
    """Production adapter; ``connect`` returns a psycopg (v3) connection."""

    _SQL = (
        "INSERT INTO application_status_log (event_id, sk_id_curr, status, created_by, metadata, automated_decision) "
        "VALUES (%s, %s, %s, %s, %s::jsonb, %s) "
        "ON CONFLICT DO NOTHING"  # event_id replay or an earlier automated decision (migration 007)
    )
    _EVENT_SEEN = "SELECT 1 FROM application_status_log WHERE event_id = %s"
    _AUTOMATED_STATUS = "SELECT status FROM application_status_log WHERE sk_id_curr = %s AND automated_decision"
    _LATEST_DISPOSITION = (
        "SELECT status FROM application_status_log WHERE sk_id_curr = %s "
        "ORDER BY id DESC LIMIT 1"  # same order as the API status and review queue
    )

    # created_at and now() are both read in the database's own clock and time zone.
    _PUBLIC_ID = "SELECT public_id FROM loan_applications WHERE sk_id_curr = %s"

    _SECONDS_SINCE_SUBMISSION = (
        "SELECT EXTRACT(EPOCH FROM (LOCALTIMESTAMP - created_at)) FROM loan_applications WHERE sk_id_curr = %s"
    )

    def __init__(self, connect):
        self._connect = connect

    def public_id(self, sk_id_curr: str) -> str | None:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(self._PUBLIC_ID, (sk_id_curr,))
                found = cur.fetchone()
            return str(found[0]) if found and found[0] is not None else None
        finally:
            conn.close()

    def seconds_since_submission(self, sk_id_curr: str) -> float | None:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(self._SECONDS_SINCE_SUBMISSION, (sk_id_curr,))
                found = cur.fetchone()
            return float(found[0]) if found and found[0] is not None else None
        finally:
            conn.close()

    def automated_status(self, sk_id_curr: str) -> str | None:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(self._AUTOMATED_STATUS, (sk_id_curr,))
                found = cur.fetchone()
            return found[0] if found else None
        finally:
            conn.close()

    def latest_disposition(self, sk_id_curr: str) -> str | None:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(self._LATEST_DISPOSITION, (sk_id_curr,))
                found = cur.fetchone()
            return found[0] if found else None
        finally:
            conn.close()

    def insert_once(self, row: StatusRow) -> RecordResult:
        return self._insert_once(row, require_review=False)

    def attach_in_review(self, row: StatusRow) -> RecordResult:
        return self._insert_once(row, require_review=True)

    def _insert_once(self, row: StatusRow, *, require_review: bool) -> RecordResult:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                if require_review:
                    # The API takes the same lock before resolving the current status. Read in a separate
                    # statement so READ COMMITTED sees decisions that committed while we waited for the lock.
                    cur.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (REVIEW_LOCK_NAMESPACE, row.sk_id_curr))
                    for query in (self._AUTOMATED_STATUS, self._LATEST_DISPOSITION):
                        cur.execute(query, (row.sk_id_curr,))
                        if cur.fetchone() != ("manual_review",):
                            return RecordResult.ALREADY_DECIDED
                try:
                    cur.execute(
                        self._SQL,
                        (row.event_id, row.sk_id_curr, row.status, row.created_by, json.dumps(row.metadata),
                         True if row.automated_decision else None),
                    )
                except Exception as exc:  # foreign key violation: application does not exist
                    if (getattr(exc, "sqlstate", None) or getattr(exc, "pgcode", None)) == "23503":
                        conn.rollback()
                        return RecordResult.UNKNOWN_APPLICATION
                    raise
                inserted = cur.rowcount == 1
                replay = False
                if not inserted:
                    cur.execute(self._EVENT_SEEN, (row.event_id,))
                    replay = cur.fetchone() is not None
            conn.commit()
            if inserted:
                return RecordResult.INSERTED
            return RecordResult.DUPLICATE if replay else RecordResult.ALREADY_DECIDED
        finally:
            conn.close()
