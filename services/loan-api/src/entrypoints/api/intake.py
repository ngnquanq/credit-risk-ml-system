"""Application intake and its idempotent submission transaction."""

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from audit.writer import AuditWriter
from authz import Action, Principal, Resource
from authz.policy import CUSTOMER_REALM
from core import get_db
from core.errors import RETRY_AFTER_SECONDS, is_data_rejected, is_dependency_unavailable, is_unique_violation
from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from identity.repository import IdentityRepository
from infrastructure.persistence.models import ApplicationSubmission
from infrastructure.persistence.models.sqlalchemy_models import (
    ApplicationIdempotency as DbApplicationIdempotency,
)
from infrastructure.persistence.models.sqlalchemy_models import (
    LoanApplication as DbLoanApplication,
)
from loguru import logger
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from workflows.submit_loan import SubmitLoanWorkflow

from .access import require_action
from .dependencies import (
    get_audit_writer,
    get_document_uploads,
    get_identity_repository,
    get_submit_loan_workflow,
)
from .documents import DocumentUploads
from .security import get_principal

router = APIRouter()
IDEMPOTENCY_TTL = timedelta(hours=24)


class SubmissionResponse(BaseModel):
    id: str
    status: str


def _utc_aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _idempotency_request_hash(actor_sub: str, key: str, submission: ApplicationSubmission) -> str:
    canonical = json.dumps(
        # Upload ids are random per attempt, so only the slots count: a retry that re-uploads the same files is the same
        # request, one that drops or adds a document is not.
        {"actor_sub": actor_sub, "key": key, "payload": submission.model_dump(mode="json", exclude={"document_ids"}),
         "document_slots": sorted(submission.document_ids or {})},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


async def _lookup_idempotency(
    db: AsyncSession, actor_sub: str, key: str, req_hash: str, now: datetime
) -> Optional[SubmissionResponse]:
    row = (
        await db.execute(
            select(DbApplicationIdempotency).where(
                DbApplicationIdempotency.actor_sub == actor_sub,
                DbApplicationIdempotency.idempotency_key == key,
            ).with_for_update()
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    if _utc_aware(row.expires_at) <= now:
        await db.delete(row)
        await db.flush()
        return None
    if row.request_hash != req_hash:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Idempotency-Key was already used with a different request payload",
        )
    return SubmissionResponse(id=str(row.public_id), status=row.status)


def _new_application_resource(principal: Principal, public_id: str) -> Resource:
    if principal.realm == CUSTOMER_REALM:
        return Resource(type="application", id=public_id, channel="self", applicant_sub=principal.sub,
                        created_by_sub=principal.sub)
    return Resource(type="application", id=public_id, channel="staff", created_by_sub=principal.sub,
                    branch_id=principal.branch_id)


@router.post(
    "/api/v1/applications",
    response_model=SubmissionResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Applications"],
    responses={
        200: {
            "model": SubmissionResponse,
            "description": "Replayed the original response for this caller and Idempotency-Key",
            "headers": {"Idempotency-Replayed": {"schema": {"type": "string", "enum": ["true"]}}},
        },
        409: {"description": "The key was reused with a different payload or the customer already has an application"},
    },
)
async def create_loan_application(
    submission: ApplicationSubmission,
    response: Response,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key", max_length=128),
    workflow: SubmitLoanWorkflow = Depends(get_submit_loan_workflow),
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
    audit: AuditWriter = Depends(get_audit_writer),
    identities: IdentityRepository = Depends(get_identity_repository),
    uploads: DocumentUploads = Depends(get_document_uploads),
):
    """Create a loan application. Ownership comes from the verified caller, never from the body."""
    idem_key: Optional[str] = None
    if idempotency_key is not None:
        idem_key = idempotency_key.strip()
        if not idem_key:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Idempotency-Key header must not be empty",
            )

    public_id = str(uuid.uuid4())
    resource = _new_application_resource(principal, public_id)
    await require_action(principal, Action.SUBMIT_APPLICATION, resource, audit,
                   {"channel": resource.channel, "branch_id": resource.branch_id,
                    "consent": submission.bureau_consent, "documents": sorted(submission.document_ids or {})})

    now = datetime.now(timezone.utc)
    req_hash: Optional[str] = None
    if idem_key is not None:
        req_hash = _idempotency_request_hash(principal.sub, idem_key, submission)
        replayed = await _lookup_idempotency(db, principal.sub, idem_key, req_hash, now)
        if replayed is not None:
            response.status_code = status.HTTP_200_OK
            response.headers["Idempotency-Replayed"] = "true"
            return replayed

    await uploads.validate(
        submission.document_ids, require_identity=resource.channel == "self"
    )

    applicant = submission.applicant
    customer_ref = await identities.resolve_or_create(applicant.full_name, applicant.citizen_id, applicant.phone)
    if (await db.execute(select(DbLoanApplication.sk_id_curr).where(DbLoanApplication.sk_id_curr == customer_ref))).first():
        if idem_key is not None and req_hash is not None:
            replayed = await _lookup_idempotency(db, principal.sub, idem_key, req_hash, now)
            if replayed is not None:
                response.status_code = status.HTTP_200_OK
                response.headers["Idempotency-Replayed"] = "true"
                return replayed
        # One retained application per customer, whatever its status (the primary key of loan_applications; ADR-0014).
        # A closed case does not free the customer; repeat lending would need a separate application identity.
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="This customer already has an application; please contact the branch")
    ownership = {
        "public_id": public_id,
        "channel": resource.channel,
        "created_by_sub": resource.created_by_sub,
        "applicant_sub": resource.applicant_sub,
        "branch_id": resource.branch_id,
        "bureau_consent_at": datetime.utcnow() if submission.bureau_consent else None,
    }
    try:
        from workflows.dtos import SubmitLoanInput

        data = submission.model_dump(exclude={"applicant"})
        output = await workflow.execute(SubmitLoanInput(sk_id_curr=customer_ref, **data), ownership)
        if idem_key is not None and req_hash is not None:
            db.add(
                DbApplicationIdempotency(
                    actor_sub=principal.sub,
                    idempotency_key=idem_key,
                    request_hash=req_hash,
                    public_id=public_id,
                    status=output.status,
                    created_at=now,
                    expires_at=now + IDEMPOTENCY_TTL,
                )
            )
        await db.commit()
    except Exception as e:
        await db.rollback()
        if is_dependency_unavailable(e):
            logger.warning(f"Could not store loan application {public_id}: {type(e).__name__}")
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Service temporarily unavailable",
                                headers={"Retry-After": str(RETRY_AFTER_SECONDS)}) from e
        if is_unique_violation(e):
            if idem_key is not None and req_hash is not None:
                replayed = await _lookup_idempotency(db, principal.sub, idem_key, req_hash, now)
                if replayed is not None:
                    response.status_code = status.HTTP_200_OK
                    response.headers["Idempotency-Replayed"] = "true"
                    return replayed
            raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                detail="This customer already has an application; please contact the branch") from e
        if is_data_rejected(e):
            # The schema should have caught it; the database check is the last line. A client error, not a server one.
            logger.warning(f"Database rejected loan application {public_id}: {type(e).__name__}")
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                                detail="The application data was not accepted") from e
        logger.exception(f"Failed to create loan application {public_id}: {type(e).__name__}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create loan application",
        )
    return SubmissionResponse(id=public_id, status=output.status)
