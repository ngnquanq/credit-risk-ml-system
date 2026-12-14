"""Manual review (E5, E11): underwriters claim, list and decide referrals; never on their own submissions."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from audit.writer import AuditEvent, AuditWriter, record_after_commit
from authz import Action, Principal, Resource, authorize
from core import get_db, settings
from decisions.status_log import REVIEW_LOCK_NAMESPACE
from fastapi import APIRouter, Depends, HTTPException, Query, status
from infrastructure.persistence.models.sqlalchemy_models import ApplicationStatusLog as DbApplicationStatusLog
from infrastructure.persistence.models.sqlalchemy_models import LoanApplication as DbLoanApplication
from infrastructure.persistence.models.sqlalchemy_models import ReviewLease as DbReviewLease
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from .access import require_action
from .dependencies import get_audit_writer
from .lookups import _application, _resource
from .security import get_principal

router = APIRouter()

NOT_FOUND = "Application not found"


class ReviewDecisionRequest(BaseModel):
    outcome: str = Field(..., pattern="^(approved|rejected)$")
    reason_code: str = Field(..., min_length=3, max_length=64)
    reason: str = Field(..., min_length=10, max_length=1000)


def _leases_enabled() -> None:
    if not settings.review_leases_enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)


@router.post("/api/v1/reviews/{application_id}/claim", tags=["Reviews"])
async def claim_review(
    application_id: str,
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
    audit: AuditWriter = Depends(get_audit_writer),
):
    """Claim or renew an exclusive 15-minute review lease."""
    _leases_enabled()
    row = await _application(db, application_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    row = (await db.execute(select(DbLoanApplication).where(
        DbLoanApplication.sk_id_curr == row.sk_id_curr
    ).with_for_update())).scalar_one()
    resource = await _resource(db, row)
    await require_action(principal, Action.CLAIM_REVIEW, resource, audit, {"operation": "claim"})
    now = datetime.now(timezone.utc)
    table = DbReviewLease.__table__
    insert = pg_insert if db.bind.dialect.name == "postgresql" else sqlite_insert
    stmt = insert(table).values(sk_id_curr=row.sk_id_curr, reviewer_sub=principal.sub,
                                expires_at=now + timedelta(minutes=15), updated_at=now)
    stmt = stmt.on_conflict_do_update(
        index_elements=[table.c.sk_id_curr],
        set_={"reviewer_sub": principal.sub, "expires_at": now + timedelta(minutes=15), "updated_at": now},
        where=or_(table.c.expires_at <= func.now(), table.c.reviewer_sub == principal.sub),
    ).returning(table.c.expires_at)
    expires_at = (await db.execute(stmt)).scalar_one_or_none()
    if expires_at is None:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Review is actively claimed by another underwriter")
    await db.commit()
    return {"application_id": resource.id, "expires_at": expires_at}


@router.delete("/api/v1/reviews/{application_id}/claim", tags=["Reviews"])
async def release_review(
    application_id: str,
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
    audit: AuditWriter = Depends(get_audit_writer),
):
    """Release the caller's review lease."""
    _leases_enabled()
    row = await _application(db, application_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    row = (await db.execute(select(DbLoanApplication).where(
        DbLoanApplication.sk_id_curr == row.sk_id_curr
    ).with_for_update())).scalar_one()
    resource = await _resource(db, row)
    await require_action(principal, Action.CLAIM_REVIEW, resource, audit, {"operation": "release"})
    lease = (await db.execute(select(DbReviewLease).where(DbReviewLease.sk_id_curr == row.sk_id_curr))).scalar_one_or_none()
    if lease is None or lease.reviewer_sub != principal.sub:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="No active review lease held by this underwriter")
    await db.delete(lease)
    await db.commit()
    return {"application_id": resource.id, "released": True}


@router.get("/api/v1/reviews", tags=["Reviews"])
async def list_reviews(
    limit: int = Query(50, ge=1, le=200),
    reason: Optional[list[str]] = Query(None, description="Only referrals opened with one of these reason codes (repeat the parameter for several)."),
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
    audit: AuditWriter = Depends(get_audit_writer),
):
    """Applications whose latest status is manual_review, oldest first (service order is SLA order).

    The filter is applied before the limit, so a rare reason is reachable behind a long queue of older referrals.
    """
    if "underwriter" not in principal.roles:
        await require_action(principal, Action.CLAIM_REVIEW, Resource(type="review_queue", id="-"), audit)
    # "since" and "reasons" come from the row that opened the review; a later attached score (reasons
    # ["score_attached"], E5 update 2026-11-28) only adds the score, it must not reset the waiting time.
    latest_ids = (
        select(func.max(DbApplicationStatusLog.id).label("max_id"))
        .group_by(DbApplicationStatusLog.sk_id_curr)
        .subquery()
    )
    active_refs = (
        select(DbApplicationStatusLog.sk_id_curr)
        .join(latest_ids, DbApplicationStatusLog.id == latest_ids.c.max_id)
        .where(DbApplicationStatusLog.status == "manual_review")
    )
    status_rows = (
        await db.execute(
            select(
                DbApplicationStatusLog.id,
                DbApplicationStatusLog.sk_id_curr,
                DbApplicationStatusLog.status,
                DbApplicationStatusLog.created_at,
                DbApplicationStatusLog.event_metadata,
            )
            .where(DbApplicationStatusLog.sk_id_curr.in_(active_refs))
            .order_by(DbApplicationStatusLog.id)
        )
    ).all()
    latest: dict[str, tuple] = {}
    opened: dict[str, tuple] = {}
    for row_id, ref, row_status, created_at, event_metadata in status_rows:
        previous = latest.get(ref)
        entry = (row_id, created_at, row_status, event_metadata)
        if row_status == "manual_review" and (previous is None or previous[2] != "manual_review"):
            opened[ref] = entry
        latest[ref] = entry
    in_review = {ref: opened[ref] for ref, entry in latest.items() if entry[2] == "manual_review" and ref in opened}
    if reason:
        wanted = set(reason)
        in_review = {
            ref: entry
            for ref, entry in in_review.items()
            if wanted & set((entry[3] or {}).get("reasons") or [])
        }
    selected_refs = sorted(in_review, key=lambda ref: (in_review[ref][1], in_review[ref][0]))[:limit]
    if not selected_refs:
        return []
    app_by_ref = {
        app_row.sk_id_curr: app_row
        for app_row in (
            await db.execute(select(DbLoanApplication).where(DbLoanApplication.sk_id_curr.in_(selected_refs)))
        ).scalars()
    }
    leases_by_ref = (
        {
            lease_row.sk_id_curr: lease_row
            for lease_row in (
                await db.execute(
                    select(DbReviewLease).where(
                        DbReviewLease.sk_id_curr.in_(selected_refs),
                        DbReviewLease.expires_at > func.now(),
                    )
                )
            ).scalars()
        }
        if settings.review_leases_enabled
        else {}
    )
    queue = []
    for ref in selected_refs:
        application = app_by_ref.get(ref)
        if application is None:
            continue
        status_entry = in_review[ref]
        latest_entry = latest[ref]
        resource = Resource(
            type="application",
            id=str(application.public_id),
            channel=application.channel,
            applicant_sub=application.applicant_sub,
            created_by_sub=application.created_by_sub,
            branch_id=application.branch_id,
            status=latest_entry[2],
            consent_recorded=application.bureau_consent_at is not None,
        )
        meta = status_entry[3] or {}
        latest_meta = latest_entry[3] or {}
        lease = leases_by_ref.get(ref)
        queue.append({
            "application_id": resource.id,
            "since": status_entry[1],
            "amt_credit": float(application.amt_credit),
            "score": latest_meta.get("score", meta.get("score")),
            "reasons": meta.get("reasons", []),
            "branch_id": application.branch_id,
            "can_review": authorize(principal, Action.REVIEW_DECISION, resource).allowed,
            "lease_active": lease is not None,
            "lease_expires_at": lease.expires_at if lease else None,
            "lease_held_by_you": lease is not None and lease.reviewer_sub == principal.sub,
            "review_lease_required": settings.review_leases_enabled,
        })
    return queue


@router.post("/api/v1/reviews/{application_id}/decision", status_code=status.HTTP_201_CREATED, tags=["Reviews"])
async def decide_review(
    application_id: str,
    body: ReviewDecisionRequest,
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
    audit: AuditWriter = Depends(get_audit_writer),
):
    """Record an underwriter's decision on an application in manual review."""
    row = await _application(db, application_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    if db.get_bind().dialect.name == "postgresql":
        # Share the recorder's transaction lock and acquire it before the lease path locks the application row.
        await db.execute(select(func.pg_advisory_xact_lock(REVIEW_LOCK_NAMESPACE, func.hashtext(row.sk_id_curr))))
    if settings.review_leases_enabled:
        # Serialize lease claims and releases with this decision.
        row = (await db.execute(select(DbLoanApplication).where(
            DbLoanApplication.sk_id_curr == row.sk_id_curr
        ).with_for_update())).scalar_one()
    # Authorization checks the latest status under the lock, even when leases are disabled.
    resource = await _resource(db, row)
    await require_action(principal, Action.REVIEW_DECISION, resource, audit, {
        "from_status": resource.status, "to_status": body.outcome,
        "reason_code": body.reason_code, "reason": body.reason,
    })
    if settings.review_leases_enabled:
        lease = (await db.execute(select(DbReviewLease).where(
            DbReviewLease.sk_id_curr == row.sk_id_curr,
            DbReviewLease.reviewer_sub == principal.sub,
            DbReviewLease.expires_at > func.now(),
        ).with_for_update())).scalar_one_or_none()
        if lease is None:
            await db.rollback()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                detail="Claim this review before recording a decision")
    event_id = f"review:{uuid.uuid4().hex}"
    db.add(DbApplicationStatusLog(
        sk_id_curr=row.sk_id_curr,
        status=body.outcome,
        created_by=principal.sub,
        event_id=event_id,
        event_metadata={"reviewer": principal.sub, "from_status": resource.status,
                        "reason_code": body.reason_code, "reason": body.reason},
    ))
    if settings.review_leases_enabled:
        await db.delete(lease)
    await db.commit()
    await record_after_commit(audit, AuditEvent(
        actor_sub=principal.sub,
        actor_realm=principal.realm,
        actor_roles=tuple(principal.roles),
        action="review_recorded",
        resource_type=resource.type,
        resource_id=resource.id,
        outcome="allowed",
        details={"event_id": event_id, "status": body.outcome, "reason_code": body.reason_code},
    ))
    return {"application_id": resource.id, "status": body.outcome}
