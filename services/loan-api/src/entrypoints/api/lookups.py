"""Lookups shared by the route modules: an application by its public id, its latest status, its authorization resource."""

from __future__ import annotations

import uuid

from authz import Resource
from infrastructure.persistence.models.sqlalchemy_models import ApplicationStatusLog as DbApplicationStatusLog
from infrastructure.persistence.models.sqlalchemy_models import LoanApplication as DbLoanApplication
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select


def _public_id(value: str) -> str | None:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


async def _application(db: AsyncSession, application_id: str) -> DbLoanApplication | None:
    public_id = _public_id(application_id)
    if public_id is None:
        return None
    return (
        await db.execute(select(DbLoanApplication).where(DbLoanApplication.public_id == public_id))
    ).scalar_one_or_none()


async def _latest_status(db: AsyncSession, customer_ref: str) -> DbApplicationStatusLog | None:
    return (await db.execute(
        select(DbApplicationStatusLog)
        .where(DbApplicationStatusLog.sk_id_curr == customer_ref)
        .order_by(DbApplicationStatusLog.id.desc())
        .limit(1)
    )).scalar_one_or_none()


async def _resource(db: AsyncSession, row: DbLoanApplication) -> Resource:
    latest = await _latest_status(db, row.sk_id_curr)
    return Resource(
        type="application",
        id=str(row.public_id),
        channel=row.channel,
        applicant_sub=row.applicant_sub,
        created_by_sub=row.created_by_sub,
        branch_id=row.branch_id,
        status=latest.status if latest else "submitted",
        consent_recorded=row.bureau_consent_at is not None,
    )
