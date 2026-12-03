"""Right to erasure of an applicant's personal data (ADR-0027)."""

from __future__ import annotations

import uuid

from audit.writer import AuditEvent, AuditWriter
from authz import Action, Principal, Resource
from core import get_db
from erasure import ErasureError, erase_applicant
from fastapi import APIRouter, Depends, HTTPException, Response, status
from infrastructure.persistence.models.sqlalchemy_models import ApplicationStatusLog as DbStatusLog
from infrastructure.persistence.models.sqlalchemy_models import LoanApplication as DbLoanApplication
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from .access import require_action
from .dependencies import get_audit_writer, get_document_store
from .security import get_principal

router = APIRouter()

NOT_FOUND = "Application not found"
_STATUS_FOR = {"application_open": status.HTTP_409_CONFLICT, "review_in_progress": status.HTTP_409_CONFLICT}


class ErasureRequest(BaseModel):
    reason: str = Field(..., min_length=10, max_length=500, description="Why, e.g. the request reference; no personal data")
    confirm: bool = Field(..., description="Must be true: erasure cannot be undone")


class ErasureResponse(BaseModel):
    application_id: str
    erased: bool = True
    already_erased: bool
    documents_deleted: int
    notes_redacted: int


@router.post("/api/v1/applications/{application_id}/erasure", response_model=ErasureResponse, tags=["Erasure"])
async def erase_applicant_data(
    application_id: str,
    body: ErasureRequest,
    response: Response,
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
    audit: AuditWriter = Depends(get_audit_writer),
    store=Depends(get_document_store),
):
    """Crypto-shred the person behind an application. Admin only; the decision record stays."""
    try:
        public_id = str(uuid.UUID(application_id))
    except ValueError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND) from None
    row = (await db.execute(select(DbLoanApplication).where(DbLoanApplication.public_id == public_id))).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    latest = (await db.execute(select(DbStatusLog).where(DbStatusLog.sk_id_curr == row.sk_id_curr)
                               .order_by(DbStatusLog.id.desc()).limit(1))).scalar_one_or_none()
    resource = Resource(type="application", id=public_id, channel=row.channel, created_by_sub=row.created_by_sub,
                        branch_id=row.branch_id, status=latest.status if latest else "submitted")
    await require_action(principal, Action.ERASE_APPLICANT, resource, audit, {"reason": body.reason})
    if not body.confirm:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="confirm must be true")
    response.headers["Cache-Control"] = "no-store"
    try:
        result = await erase_applicant(db, row, principal.sub, store)
    except ErasureError as exc:
        await audit.record(AuditEvent(
            actor_sub=principal.sub, actor_realm=principal.realm, actor_roles=tuple(principal.roles),
            action="erasure", resource_type="application", resource_id=public_id, outcome="denied",
            details={"code": exc.code}))
        raise HTTPException(status_code=_STATUS_FOR.get(exc.code, 409),
                            detail={"error": exc.code, "message": str(exc)}) from None
    except Exception as exc:
        await db.rollback()
        await audit.record(AuditEvent(
            actor_sub=principal.sub, actor_realm=principal.realm, actor_roles=tuple(principal.roles),
            action="erasure", resource_type="application", resource_id=public_id, outcome="error",
            details={"error": type(exc).__name__}))
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Erasure did not complete; nothing was changed, retry") from None
    await audit.record(AuditEvent(
        actor_sub=principal.sub, actor_realm=principal.realm, actor_roles=tuple(principal.roles),
        action="erasure", resource_type="application", resource_id=public_id, outcome="allowed",
        details={"already_erased": result.already_erased, "documents_deleted": result.documents_deleted,
                 "notes_redacted": result.notes_redacted}))  # ids and counts only; the reason is in the authz event
    return ErasureResponse(application_id=public_id, already_erased=result.already_erased,
                           documents_deleted=result.documents_deleted, notes_redacted=result.notes_redacted)
