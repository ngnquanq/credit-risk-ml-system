"""Crypto-shredding of one applicant (ADR-0027).

Each personal field is a token that carries its own wrapped data key (``identity/crypto.py``), so removing the tokens
removes the wrapped keys with them: nothing is left that the key-encryption key could open. The identity row stays as a
tombstone (opaque ``customer_ref``, ``erased_at``, ``erased_by``) so decisions, scores, reason codes and audit rows
keep their keys and stay reportable. Free text that staff typed about the person (case notes, override notes) is
redacted, and the uploaded identity documents are deleted from object storage.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from infrastructure.persistence.models.sqlalchemy_models import (
    ApplicantIdentity,
    ApplicationStatusLog,
    CaseNote,
    LoanApplication,
    ReviewLease,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

DECIDED = frozenset({"approved", "rejected"})
REDACTED = "[erased]"
DOCUMENT_COLUMNS = tuple(f"document_id_{n}" for n in range(2, 22))


class ErasureError(Exception):
    """The erasure was refused; ``code`` is stable for the API."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ErasureResult:
    application_id: str
    already_erased: bool
    documents_deleted: int = 0
    notes_redacted: int = 0


def document_keys(application: LoanApplication) -> list[str]:
    return [v for c in DOCUMENT_COLUMNS if (v := getattr(application, c, None))]


async def erase_applicant(db: AsyncSession, application: LoanApplication, actor_sub: str, store=None) -> ErasureResult:
    """Erase the person behind ``application``. Idempotent: a second call changes nothing and says so.

    Refuses while the file is open (no automated or human decision yet, or a decided-in-review case with no outcome):
    the reviewer still needs the person. The caller authorizes and audits; this function only changes data and
    commits once, after the object-store deletes succeed.
    """
    ref = application.sk_id_curr
    identity = (await db.execute(select(ApplicantIdentity).where(ApplicantIdentity.customer_ref == ref)
                                 .with_for_update())).scalar_one_or_none()
    if identity is not None and identity.erased_at is not None:
        return ErasureResult(str(application.public_id), already_erased=True)

    latest = (await db.execute(select(ApplicationStatusLog).where(ApplicationStatusLog.sk_id_curr == ref)
                               .order_by(ApplicationStatusLog.id.desc()).limit(1))).scalar_one_or_none()
    if latest is None or latest.status not in DECIDED:
        raise ErasureError("application_open", "The application has no final decision yet; erase after it is decided")
    lease = (await db.execute(select(ReviewLease).where(ReviewLease.sk_id_curr == ref))).scalar_one_or_none()
    if lease is not None:
        raise ErasureError("review_in_progress", "A review lease is held on this application")

    keys = document_keys(application)
    if store is not None:
        for key in keys:  # first, so a storage failure leaves the database untouched and the call retryable
            await store.delete(key)
    for column in DOCUMENT_COLUMNS:
        if getattr(application, column, None) is not None:
            setattr(application, column, None)

    now = datetime.now(timezone.utc)
    if identity is not None:
        identity.citizen_id_hmac = identity.full_name_enc = identity.citizen_id_enc = identity.phone_enc = None
        identity.citizen_id_last3 = identity.phone_last3 = identity.key_id = None
        identity.erased_at, identity.erased_by = now, actor_sub[:64]
    else:  # no identity row (historical import): leave a tombstone so the portal can say "erased"
        db.add(ApplicantIdentity(customer_ref=ref, erased_at=now, erased_by=actor_sub[:64]))

    notes = (await db.execute(select(CaseNote).where(CaseNote.sk_id_curr == ref))).scalars().all()
    for note in notes:
        note.text = REDACTED
    redacted = len(notes)
    rows = (await db.execute(select(ApplicationStatusLog).where(ApplicationStatusLog.sk_id_curr == ref))).scalars().all()
    for row in rows:
        meta = row.event_metadata
        if isinstance(meta, dict) and meta.get("note"):
            row.event_metadata = {**meta, "note": REDACTED}
            redacted += 1
    await db.commit()
    return ErasureResult(str(application.public_id), already_erased=False, documents_deleted=len(keys),
                         notes_redacted=redacted)
