"""Override of an automated decision by a senior underwriter (ADR-0025).

High side: an automated approve is reversed to reject, at any score. Low side: an automated reject is reversed to
approve, only when the score is at or below the hard floor (``APP_OVERRIDE_LOWSIDE_FLOOR``). Every override carries a
reason code from the catalog (no "other"), is idempotent by event id, happens at most once per application, and is
recorded in the status log and the audit chain. The free-text note stays in the status log; reporting never reads it.
"""

from __future__ import annotations

import math
import uuid
from typing import Literal

from audit.writer import AuditEvent, AuditWriter
from authz import Action, Principal, Resource
from core import get_db, settings
from core.errors import is_unique_violation
from decisions import override_reasons
from fastapi import APIRouter, Depends, HTTPException, Response, status
from infrastructure.persistence.models.sqlalchemy_models import ApplicationStatusLog as DbStatusLog
from infrastructure.persistence.models.sqlalchemy_models import LoanApplication as DbLoanApplication
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from .access import require_action
from .dependencies import get_audit_writer
from .security import get_principal

router = APIRouter()

NOT_FOUND = "Application not found"
AUTOMATED_RECORDER = "decision-recorder"  # created_by of the rows the decision recorder writes
OVERRIDE_KIND = "override"
_DIRECTION_FOR = {"approved": "high_side", "rejected": "low_side"}
_TARGET_FOR = {"high_side": "rejected", "low_side": "approved"}


class OverrideRequest(BaseModel):
    direction: Literal["high_side", "low_side"]
    reason_code: str = Field(..., min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$")
    note: str | None = Field(default=None, max_length=1000)
    event_id: str | None = Field(
        default=None, min_length=8, max_length=48, pattern=r"^[A-Za-z0-9_.:-]+$",
        description="Client-chosen id; sending the same one again returns the recorded override instead of a new one",
    )



class OverrideResult(BaseModel):
    application_id: str
    status: Literal["approved", "rejected"]
    direction: Literal["high_side", "low_side"]
    from_status: Literal["approved", "rejected"]
    reason_code: str
    event_id: str
    replayed: bool = False


class OverrideReasonCode(BaseModel):
    code: str
    category: str
    directions: list[str]
    text: str


class OverridePolicy(BaseModel):
    lowside_floor: float
    four_eyes: bool
    reason_codes: list[OverrideReasonCode]


def _score_of(meta: dict) -> tuple[float | None, str]:
    raw = meta.get("score", meta.get("probability"))
    try:
        score = float(raw) if raw is not None else None
    except (TypeError, ValueError):
        score = None
    if score is not None and (not math.isfinite(score) or not 0 <= score <= 1):
        score = None
    return score, str(meta.get("score_orientation") or "")


async def _application(db: AsyncSession, application_id: str) -> DbLoanApplication | None:
    try:
        public_id = str(uuid.UUID(application_id))
    except ValueError:
        return None
    return (await db.execute(select(DbLoanApplication).where(DbLoanApplication.public_id == public_id))
            ).scalar_one_or_none()


async def _rows(db: AsyncSession, sk_id_curr: str) -> list[DbStatusLog]:
    return list((await db.execute(
        select(DbStatusLog).where(DbStatusLog.sk_id_curr == sk_id_curr).order_by(DbStatusLog.id)
    )).scalars())


def _result(application_id: str, row: DbStatusLog, replayed: bool) -> OverrideResult:
    meta = row.event_metadata or {}
    return OverrideResult(
        application_id=application_id, status=row.status, direction=meta["override_direction"],
        from_status=meta["from_status"], reason_code=meta["reason_code"], event_id=meta["client_event_id"],
        replayed=replayed,
    )


def _refuse(code: int, message: str) -> HTTPException:
    return HTTPException(status_code=code, detail=message)


@router.get("/api/v1/overrides/policy", response_model=OverridePolicy, tags=["Overrides"])
async def override_policy(
    locale: Literal["en", "vi"] = "en",
    principal: Principal = Depends(get_principal),
    audit: AuditWriter = Depends(get_audit_writer),
):
    """The floor, the four-eyes setting and the reason-code catalog the override form shows."""
    await require_action(principal, Action.READ_OVERRIDE_POLICY, Resource(type="override_policy", id="-"), audit)
    return OverridePolicy(lowside_floor=settings.override_lowside_floor, four_eyes=settings.override_four_eyes,
                          reason_codes=override_reasons.listing(locale))


@router.post("/api/v1/applications/{application_id}/override", response_model=OverrideResult,
             status_code=status.HTTP_201_CREATED, tags=["Overrides"])
async def override_decision(
    application_id: str,
    body: OverrideRequest,
    response: Response,
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
    audit: AuditWriter = Depends(get_audit_writer),
):
    """Reverse the automated approve or reject of an application (senior underwriter, reason code required)."""
    app_row = await _application(db, application_id)
    if app_row is None:
        raise _refuse(status.HTTP_404_NOT_FOUND, NOT_FOUND)
    # Serialize overrides of one application (the partial unique index in migration 018 is the backstop).
    app_row = (await db.execute(select(DbLoanApplication).where(
        DbLoanApplication.sk_id_curr == app_row.sk_id_curr).with_for_update())).scalar_one()
    rows = await _rows(db, app_row.sk_id_curr)
    latest = rows[-1] if rows else None
    resource = Resource(type="application", id=str(app_row.public_id), channel=app_row.channel,
                        created_by_sub=app_row.created_by_sub, branch_id=app_row.branch_id,
                        status=latest.status if latest else "submitted")
    audit_details = {"direction": body.direction, "reason_code": body.reason_code, "from_status": resource.status}
    await require_action(principal, Action.OVERRIDE_DECISION, resource, audit, audit_details)

    wanted_event = f"{OVERRIDE_KIND}:{body.event_id}" if body.event_id else None
    previous = next((r for r in rows if (r.event_metadata or {}).get("kind") == OVERRIDE_KIND), None)
    if previous is not None:
        if wanted_event is not None and previous.event_id == wanted_event and previous.created_by == principal.sub:
            response.status_code = status.HTTP_200_OK
            return _result(resource.id, previous, replayed=True)
        raise _refuse(status.HTTP_409_CONFLICT, "This application already has an override; there is one per application")

    automated = next((r for r in rows if r.created_by == AUTOMATED_RECORDER and r.status in _DIRECTION_FOR), None)
    if automated is None:
        raise _refuse(status.HTTP_409_CONFLICT, "Only an automated approve or reject can be overridden")
    if latest is None or latest.id != automated.id:
        raise _refuse(status.HTTP_409_CONFLICT, "A person has already decided this application")
    if _DIRECTION_FOR[automated.status] != body.direction:
        raise _refuse(status.HTTP_422_UNPROCESSABLE_ENTITY,
                      f"The automated decision is {automated.status}; direction must be {_DIRECTION_FOR[automated.status]}")
    if not override_reasons.allowed(body.reason_code, body.direction):
        raise _refuse(status.HTTP_422_UNPROCESSABLE_ENTITY,
                      "Reason code is not in the override catalog for this direction")
    score, orientation = _score_of(automated.event_metadata or {})
    if body.direction == "low_side":
        if score is None or orientation in {"higher_is_safer", "higher_is_better"}:
            raise _refuse(status.HTTP_422_UNPROCESSABLE_ENTITY,
                          "A low-side override needs a recorded probability of default to check against the floor")
        if score > settings.override_lowside_floor:
            raise _refuse(status.HTTP_422_UNPROCESSABLE_ENTITY,
                          f"Low-side override refused: score {score:.3f} is above the floor {settings.override_lowside_floor:.3f}")
    if settings.override_four_eyes:
        raise _refuse(status.HTTP_503_SERVICE_UNAVAILABLE,
                      "Overrides requiring independent approval are unavailable")

    client_event = body.event_id or uuid.uuid4().hex
    target = _TARGET_FOR[body.direction]
    metadata = {
        "kind": OVERRIDE_KIND, "override_direction": body.direction, "reviewer": principal.sub,
        "from_status": automated.status, "reason_code": body.reason_code, "client_event_id": client_event,
        "score": score, "floor": settings.override_lowside_floor if body.direction == "low_side" else None,
        "note": body.note,
    }
    row = DbStatusLog(sk_id_curr=app_row.sk_id_curr, status=target, created_by=principal.sub,
                      event_id=f"{OVERRIDE_KIND}:{client_event}", event_metadata=metadata)
    db.add(row)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if is_unique_violation(exc):
            raise _refuse(status.HTTP_409_CONFLICT, "This application already has an override") from None
        raise
    await audit.record(AuditEvent(
        actor_sub=principal.sub, actor_realm=principal.realm, actor_roles=tuple(principal.roles),
        action="override_recorded", resource_type=resource.type, resource_id=resource.id,
        outcome="allowed", details={**audit_details, "event_id": row.event_id, "status": target},
    ))
    return _result(resource.id, row, replayed=False)
