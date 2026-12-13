"""
Main FastAPI application entry point.
Home Credit Loan Application API.

Every application is addressed by its opaque ``public_id`` (ADR-0014). The internal customer key
(``sk_id_curr``) joins the operational, streaming and warehouse data and never leaves the API.
Applicant names, citizen IDs and phone numbers live encrypted in ``applicant_identity``; responses
carry masked values, and the unmasked ones only come from ``identity:reveal`` with a reason.
"""

import asyncio
import hashlib
import json
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

from audit.writer import AuditReader, AuditWriter
from authz import Action, Principal, Resource, authorize
from authz.policy import CUSTOMER_REALM
from core import close_db, get_db, init_db, settings
from core import metrics
from core.loadshed import LoadShedMiddleware
from core.security_headers import SecurityHeadersMiddleware
from core.errors import RETRY_AFTER_SECONDS, is_data_rejected, is_dependency_unavailable, is_unique_violation
from core.log_setup import setup_logging
from core.tracing import setup_tracing
from decisions.reasons import applicant_reasons
from decisions.status_log import REVIEW_LOCK_NAMESPACE
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from identity import mask_citizen_id
from identity.repository import IdentityRepository
from infrastructure.persistence.models import (
    ApplicationSubmission,
    HealthResponse,
    LoanApplicationResponse,
)
from infrastructure.persistence.models.sqlalchemy_models import (
    ApplicationIdempotency as DbApplicationIdempotency,
)
from infrastructure.persistence.models.sqlalchemy_models import (
    ApplicationStatusLog as DbApplicationStatusLog,
)
from infrastructure.persistence.models.sqlalchemy_models import (
    CaseNote as DbCaseNote,
)
from infrastructure.persistence.models.sqlalchemy_models import (
    LoanApplication as DbLoanApplication,
)
from infrastructure.persistence.models.sqlalchemy_models import ReviewLease as DbReviewLease
from loguru import logger

# Tracing
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy import func, or_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from workflows.submit_loan import SubmitLoanWorkflow

from .access import require_action
from .dependencies import (
    _document_store,
    get_audit_reader,
    get_audit_writer,
    get_document_uploads,
    get_identity_repository,
    get_profile_provider,
    get_submit_loan_workflow,
)
from .documents import DocumentUploads
from .erasure import router as erasure_router
from .overrides import router as overrides_router
from .policy_changes import router as policy_changes_router
from .security import get_principal

# Initialize tracing
tracer = setup_tracing("api-service", sampling_rate=0.1)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager."""
    setup_logging("api")  # again, so a bare `uvicorn entrypoints.api.main:app` logs in the contract's shape too
    logger.info("Starting Home Credit Loan API...", event="api.starting")
    if not settings.debug:
        # E11: never serve /api/v1 without a trusted identity provider outside debug mode.
        if not settings.oidc_issuer_list:
            raise RuntimeError("APP_OIDC_ISSUERS is empty; refusing to start without token verification")
        # ADR-0014: never accept personal data without the keys to encrypt it.
        if settings.pii_keks is None or settings.pii_hmac_key is None:
            raise RuntimeError("APP_PII_KEKS and APP_PII_HMAC_KEY are required")
    await init_db()
    await asyncio.to_thread(_document_store().ensure_bucket)
    yield
    logger.info("Shutting down Home Credit Loan API...")
    await close_db()


# Create FastAPI application
app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="API for Home Credit loan applications with document upload support",
    lifespan=lifespan,
    docs_url="/docs" if settings.debug else None,
    redoc_url="/redoc" if settings.debug else None,
)

# Add CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o for o in settings.cors_origins if o != "*"],
    # Portals call the API from their server (BFF, ADR-0012); browsers never send credentials here.
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "Authorization", "Accept-Language", "Idempotency-Key"],
)

# Auto-instrument FastAPI with tracing
FastAPIInstrumentor.instrument_app(app)

# Load shedding above capacity (429 with Retry-After). Added before the metrics middleware so that one counts it too.
app.add_middleware(LoadShedMiddleware, max_in_flight=settings.max_in_flight)

# Prometheus: crs_api_http_requests_total{route,code} for the SLOs. Added last, so it is the outermost middleware
# and counts the status the client really gets (CORS preflights and error responses included).
app.add_middleware(metrics.MetricsMiddleware)

# Hardening headers on every response, including 429s and errors. Outermost so nothing downstream skips them.
app.add_middleware(SecurityHeadersMiddleware)


def _unavailable(detail: str = "A dependency is temporarily unavailable, please retry") -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                        headers={"Retry-After": str(RETRY_AFTER_SECONDS)})


@app.exception_handler(SQLAlchemyError)
@app.exception_handler(OSError)
@app.exception_handler(asyncio.TimeoutError)
async def _dependency_errors(request: Request, exc: Exception) -> JSONResponse:
    """Database and network failures: 503 with Retry-After when the dependency is the problem, else a logged 500."""
    if is_dependency_unavailable(exc):
        logger.warning(f"Dependency unavailable on {request.method} {request.url.path}: {type(exc).__name__}",
                       event="api.dependency.unavailable")
        return _unavailable()
    logger.opt(exception=exc).error(f"Unhandled {type(exc).__name__} on {request.method} {request.url.path}")
    return JSONResponse({"detail": "Internal server error"}, status_code=status.HTTP_500_INTERNAL_SERVER_ERROR)


try:  # the key service (KMS) raises botocore errors; boto3 is only needed with APP_PII_KEY_PROVIDER=kms
    from botocore.exceptions import BotoCoreError, ClientError

    app.add_exception_handler(BotoCoreError, _dependency_errors)
    app.add_exception_handler(ClientError, _dependency_errors)
except ImportError:  # pragma: no cover
    pass


@app.get("/metrics", include_in_schema=False)
async def prometheus_metrics() -> Response:
    """Scraped inside the cluster only: the public ingress routes /api/v1 and nothing else."""
    body, content_type = metrics.render()
    return Response(content=body, media_type=content_type)

NOT_FOUND = "Application not found"
NO_STORE = {"Cache-Control": "no-store"}
IDEMPOTENCY_TTL = timedelta(hours=24)


class PreSignedURLRequest(BaseModel):
    document_type: int = Field(..., description="Document slot (2-21)")
    content_type: Literal["application/pdf", "image/jpeg", "image/png"]


class PreSignedURLResponse(BaseModel):
    upload_url: str = Field(..., description="POST the form here (multipart), fields first, file last")
    fields: dict[str, str]
    document_id: str
    max_bytes: int


class SubmissionResponse(BaseModel):
    id: str
    status: str


def _utc_aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _idempotency_request_hash(actor_sub: str, key: str, submission: ApplicationSubmission) -> str:
    canonical = json.dumps(
        {"actor_sub": actor_sub, "key": key, "payload": submission.model_dump(mode="json")},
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


# Health check endpoints
@app.get("/livez", include_in_schema=False)
def liveness() -> dict[str, str]:
    return {"status": "alive"}


@app.get("/readyz", response_model=HealthResponse, include_in_schema=False)
async def readiness(response: Response, db: AsyncSession = Depends(get_db)):
    health = await health_check(db)
    if health.status != "healthy":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return health


@app.get("/health", response_model=HealthResponse, tags=["Health"])
async def health_check(db: AsyncSession = Depends(get_db)):
    """Health check endpoint."""
    try:
        await db.execute(select(1))
        database_connected = True
    except Exception as e:
        logger.error(f"Database health check failed: {e}")
        database_connected = False

    return HealthResponse(
        status="healthy" if database_connected else "unhealthy",
        timestamp=datetime.utcnow()
    )


# ---------------------------------------------------------------------------
# Lookups and authorization helpers (E11): load only what the policy needs, decide, audit.
# ---------------------------------------------------------------------------
def _locale(request: Request) -> str:
    return "en" if request.headers.get("accept-language", "").lower().startswith("en") else "vi"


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


async def _status_rows(db: AsyncSession, customer_ref: str) -> list[DbApplicationStatusLog]:
    return list((await db.execute(
        select(DbApplicationStatusLog)
        .where(DbApplicationStatusLog.sk_id_curr == customer_ref)
        .order_by(DbApplicationStatusLog.id)
    )).scalars())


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


def _new_application_resource(principal: Principal, public_id: str) -> Resource:
    if principal.realm == CUSTOMER_REALM:
        return Resource(type="application", id=public_id, channel="self", applicant_sub=principal.sub,
                        created_by_sub=principal.sub)
    return Resource(type="application", id=public_id, channel="staff", created_by_sub=principal.sub,
                    branch_id=principal.branch_id)


async def _require_application(db: AsyncSession, application_id: str, principal: Principal, action: Action,
                               audit: AuditWriter, details: dict | None = None
                               ) -> tuple[DbLoanApplication, Resource]:
    row = await _application(db, application_id)
    if row is None:
        # Same answer for malformed, unknown and other people's guesses: ids are not an oracle.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    resource = await _resource(db, row)
    await require_action(principal, action, resource, audit, details)
    return row, resource


# ---------------------------------------------------------------------------
# Documents: browsers upload straight to storage with a presigned POST policy.
# ---------------------------------------------------------------------------
@app.post("/api/v1/presigned-url", response_model=PreSignedURLResponse, tags=["Documents"])
async def get_presigned_url(
    request: PreSignedURLRequest,
    principal: Principal = Depends(get_principal),
    audit: AuditWriter = Depends(get_audit_writer),
    uploads: DocumentUploads = Depends(get_document_uploads),
):
    """One-object upload policy: key, content type and size are fixed by the API."""
    # Uploading is part of submitting: the same rules decide who may do it (E11).
    await require_action(principal, Action.SUBMIT_APPLICATION, _new_application_resource(principal, "upload"), audit,
                   {"document_type": request.document_type})
    key, url, fields = uploads.presign(request.document_type, request.content_type)
    return PreSignedURLResponse(upload_url=url, fields=fields, document_id=key, max_bytes=uploads.max_bytes)


# ---------------------------------------------------------------------------
# Applications
# ---------------------------------------------------------------------------
@app.post(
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


@app.get("/api/v1/me/applications", tags=["Applications"])
async def my_applications(
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
    audit: AuditWriter = Depends(get_audit_writer),
):
    """The signed-in applicant's own applications, newest first."""
    await require_action(principal, Action.READ_APPLICATION,
                   Resource(type="application", id="me", channel="self", applicant_sub=principal.sub), audit)
    rows = (await db.execute(
        select(DbLoanApplication).where(DbLoanApplication.applicant_sub == principal.sub)
        .order_by(DbLoanApplication.created_at.desc())
    )).scalars().all()
    out = []
    for row in rows:
        latest = await _latest_status(db, row.sk_id_curr)
        out.append({"id": str(row.public_id), "amt_credit": float(row.amt_credit), "created_at": row.created_at,
                    "status": latest.status if latest else "submitted"})
    return out


@app.get("/api/v1/applications/{application_id}", response_model=LoanApplicationResponse, tags=["Applications"])
async def get_loan_application(
    application_id: str,
    response: Response,
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
    audit: AuditWriter = Depends(get_audit_writer),
    identities: IdentityRepository = Depends(get_identity_repository),
):
    """Loan data with the applicant's name and masked citizen ID and phone."""
    row, _ = await _require_application(db, application_id, principal, Action.READ_APPLICATION, audit)
    response.headers.update(NO_STORE)
    masked = await identities.masked(row.sk_id_curr)
    erased = await identities.is_erased(row.sk_id_curr)
    data = {c.key: getattr(row, c.key) for c in DbLoanApplication.__table__.columns}
    data.update(id=str(row.public_id), applicant=masked.as_dict() if masked else None, erased=erased,
                documents=[] if erased else sorted(k for k, v in data.items() if k.startswith("document_id_") and v))
    return LoanApplicationResponse.model_validate(data)


class RevealRequest(BaseModel):
    reason: str = Field(..., min_length=10, max_length=500)


@app.post("/api/v1/applications/{application_id}/identity:reveal", tags=["Applications"])
async def reveal_identity(
    application_id: str,
    body: RevealRequest,
    response: Response,
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
    audit: AuditWriter = Depends(get_audit_writer),
    identities: IdentityRepository = Depends(get_identity_repository),
):
    """Unmasked citizen ID and phone for whoever works the case; the reason is audited, the values never."""
    row, _ = await _require_application(db, application_id, principal, Action.REVEAL_IDENTITY, audit,
                                        {"reason": body.reason, "fields": ["citizen_id", "phone"]})
    response.headers.update(NO_STORE)
    revealed = await identities.reveal(row.sk_id_curr)
    if revealed is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No identity recorded")
    logger.info("Identity revealed", event="identity.pii.accessed",
                actor={"id": principal.sub, "type": principal.realm, "role": ",".join(sorted(principal.roles))},
                target={"type": "application", "id": application_id}, action="reveal_identity", status="SUCCESS",
                fields_accessed=["citizen_id", "phone"])  # the names of the fields, never their values
    return revealed


class AttachDocumentRequest(BaseModel):
    slot: int = Field(..., ge=2, le=21)
    document_id: str


@app.post("/api/v1/applications/{application_id}/documents", status_code=status.HTTP_201_CREATED,
          tags=["Documents"])
async def attach_document(
    application_id: str,
    body: AttachDocumentRequest,
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
    audit: AuditWriter = Depends(get_audit_writer),
    uploads: DocumentUploads = Depends(get_document_uploads),
):
    """Add a document the caller uploaded to an open application (e.g. payslips during review)."""
    slot = f"document_id_{body.slot}"
    row, resource = await _require_application(db, application_id, principal, Action.ATTACH_DOCUMENT, audit,
                                               {"slot": slot})
    await uploads.validate({slot: body.document_id})
    setattr(row, slot, body.document_id)
    row.updated_at = datetime.utcnow()
    await db.commit()
    return {"application_id": resource.id, "slot": slot}


@app.get("/api/v1/applications/{application_id}/status", tags=["Applications"])
async def get_application_status(
    application_id: str,
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
    audit: AuditWriter = Depends(get_audit_writer),
):
    """Latest status; ``submitted`` until a decision is recorded (E5)."""
    row, resource = await _require_application(db, application_id, principal, Action.READ_DECISION, audit)
    latest = await _latest_status(db, row.sk_id_curr)
    return {
        "application_id": resource.id,
        "status": latest.status if latest else "submitted",
        "updated_at": latest.created_at if latest else None,
    }


@app.get("/api/v1/applications/{application_id}/decision", tags=["Decisions"])
async def get_decision(
    application_id: str,
    request: Request,
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
    audit: AuditWriter = Depends(get_audit_writer),
):
    """Decision, plain-language reasons (Accept-Language: vi or en) and the status timeline.

    No score or contributions (ADR-0013), and the timeline carries statuses and times only.
    """
    row, resource = await _require_application(db, application_id, principal, Action.READ_DECISION, audit)
    rows = await _status_rows(db, row.sk_id_curr)
    history = [{"status": "submitted", "at": row.created_at}] + [{"status": r.status, "at": r.created_at} for r in rows]
    latest = rows[-1] if rows else None
    status_now = latest.status if latest else "submitted"
    return {
        "application_id": resource.id,
        "status": latest.status if latest else "submitted",
        "amt_credit": float(row.amt_credit),
        "submitted_at": row.created_at,
        "decided_at": latest.created_at if latest else None,
        "reasons": applicant_reasons(status_now, [(r.status, r.event_metadata) for r in rows], _locale(request)),
        "history": history,
    }


@app.get("/api/v1/applications/{application_id}/explanation", tags=["Decisions"])
async def get_explanation(
    application_id: str,
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
    audit: AuditWriter = Depends(get_audit_writer),
):
    """Score, band, contributions and versions of the automated decision (underwriter, auditor)."""
    row, resource = await _require_application(db, application_id, principal, Action.READ_EXPLANATION, audit)
    decided = (
        await db.execute(
            select(DbApplicationStatusLog)
            .where(DbApplicationStatusLog.sk_id_curr == row.sk_id_curr,
                   DbApplicationStatusLog.created_by == "decision-recorder")
            .order_by(DbApplicationStatusLog.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if decided is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No automated decision recorded yet")
    meta = decided.event_metadata or {}
    return {
        "application_id": resource.id,
        "status": decided.status,
        "decided_at": decided.created_at,
        **{k: meta.get(k) for k in ("band", "score", "bands", "reasons", "reason_codes", "contributions",
                                    "explanation", "model", "model_version", "feature_set_sha256")},
    }


# ---------------------------------------------------------------------------
# Manual review (E5, E11): underwriters decide; never on their own submissions.
# ---------------------------------------------------------------------------
class ReviewDecisionRequest(BaseModel):
    outcome: str = Field(..., pattern="^(approved|rejected)$")
    reason_code: str = Field(..., min_length=3, max_length=64)
    reason: str = Field(..., min_length=10, max_length=1000)


def _leases_enabled() -> None:
    if not settings.review_leases_enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)


@app.post("/api/v1/reviews/{application_id}/claim", tags=["Reviews"])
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


@app.delete("/api/v1/reviews/{application_id}/claim", tags=["Reviews"])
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


@app.get("/api/v1/reviews", tags=["Reviews"])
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


@app.post("/api/v1/reviews/{application_id}/decision", status_code=status.HTTP_201_CREATED, tags=["Reviews"])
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
    db.add(DbApplicationStatusLog(
        sk_id_curr=row.sk_id_curr,
        status=body.outcome,
        created_by=principal.sub,
        event_id=f"review:{uuid.uuid4().hex}",
        event_metadata={"reviewer": principal.sub, "from_status": resource.status,
                        "reason_code": body.reason_code, "reason": body.reason},
    ))
    if settings.review_leases_enabled:
        await db.delete(lease)
    await db.commit()
    return {"application_id": resource.id, "status": body.outcome}


app.include_router(policy_changes_router)
app.include_router(overrides_router)
app.include_router(erasure_router)


# ---------------------------------------------------------------------------
# Audit trace (E13): auditors reconstruct who did what to one resource.
# ---------------------------------------------------------------------------
@app.get("/api/v1/audit", tags=["Audit"])
async def audit_trace(
    resource: str = Query(..., pattern=r"^(application|policy|customer):[A-Za-z0-9_.:-]{1,64}$"),
    principal: Principal = Depends(get_principal),
    audit: AuditWriter = Depends(get_audit_writer),
    reader: AuditReader | None = Depends(get_audit_reader),
):
    resource_type, resource_id = resource.split(":", 1)
    # The auditor's own search is audited too.
    await require_action(principal, Action.READ_AUDIT, Resource(type=resource_type, id=resource_id), audit)
    if reader is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Audit store is not configured")
    return {"resource": resource, "events": await reader.trace(resource_type, resource_id)}


# ---------------------------------------------------------------------------
# Case notes, internal customer factors and lookups (ADR-0013)
# ---------------------------------------------------------------------------
class CaseNoteRequest(BaseModel):
    kind: str = Field(..., pattern="^(note|concern)$")
    text: str = Field(..., min_length=10, max_length=1000)


@app.post("/api/v1/applications/{application_id}/notes", status_code=status.HTTP_201_CREATED, tags=["Cases"])
async def add_case_note(
    application_id: str,
    body: CaseNoteRequest,
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
    audit: AuditWriter = Depends(get_audit_writer),
):
    action = Action.FLAG_CONCERN if body.kind == "concern" else Action.ADD_CASE_NOTE
    row, resource = await _require_application(db, application_id, principal, action, audit,
                                               {"note_length": len(body.text), "concern_type": body.kind})
    db.add(DbCaseNote(sk_id_curr=row.sk_id_curr, kind=body.kind, text=body.text, author_sub=principal.sub))
    await db.commit()
    return {"application_id": resource.id, "kind": body.kind}


@app.get("/api/v1/applications/{application_id}/notes", tags=["Cases"])
async def list_case_notes(
    application_id: str,
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
    audit: AuditWriter = Depends(get_audit_writer),
):
    row, _ = await _require_application(db, application_id, principal, Action.READ_APPLICATION, audit)
    rows = (await db.execute(
        select(DbCaseNote).where(DbCaseNote.sk_id_curr == row.sk_id_curr).order_by(DbCaseNote.id)
    )).scalars().all()
    return [{"kind": r.kind, "text": r.text, "author_sub": r.author_sub, "created_at": r.created_at} for r in rows]


@app.get("/api/v1/applications/{application_id}/customer-profile", tags=["Cases"])
async def customer_profile(
    application_id: str,
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
    audit: AuditWriter = Depends(get_audit_writer),
    provider=Depends(get_profile_provider),
):
    """Internal factors, only for the application being handled and after consent (ADR-0013)."""
    row, _ = await _require_application(db, application_id, principal, Action.READ_CUSTOMER_PROFILE, audit)
    customer_ref = row.sk_id_curr
    # End the read transaction before calling the warehouse: a slow external call must never
    # hold database locks (seen locally: an idle transaction blocked TRUNCATE for minutes).
    await db.commit()
    try:
        return await asyncio.wait_for(provider.profile(customer_ref), timeout=settings.profile_timeout_seconds)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No history for this customer")
    except Exception as exc:  # timeout or warehouse down: degrade, never hang the case view (E15)
        logger.warning(f"Customer profile unavailable for application {application_id}: {type(exc).__name__}")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Customer history is unavailable")


class CustomerLookupRequest(BaseModel):
    """The citizen ID travels in the body, never in a path or query string (ADR-0014)."""

    citizen_id: str
    purpose: Literal["co_applicant", "guarantor", "customer_present"]

    @field_validator("citizen_id")
    @classmethod
    def _citizen_id(cls, value: str) -> str:
        from identity import normalize_citizen_id

        return normalize_citizen_id(value)


@app.post("/api/v1/customers:lookup", tags=["Cases"])
async def lookup_customer(
    body: CustomerLookupRequest,
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
    audit: AuditWriter = Depends(get_audit_writer),
    identities: IdentityRepository = Depends(get_identity_repository),
):
    """Exact citizen-ID lookup with a stated purpose; counts and statuses only (ADR-0013)."""
    preflight_resource = Resource(type="customer", id="unknown", purpose=body.purpose)
    if not authorize(principal, Action.LOOKUP_CUSTOMER, preflight_resource).allowed:
        await require_action(principal, Action.LOOKUP_CUSTOMER, preflight_resource, audit,
                             {"purpose": body.purpose})
    customer_ref = await identities.customer_ref_for(body.citizen_id)
    rows = (await db.execute(
        select(DbLoanApplication).where(DbLoanApplication.sk_id_curr == customer_ref)
    )).scalars().all() if customer_ref else []
    same_branch = bool(principal.branch_id) and any(r.branch_id == principal.branch_id for r in rows)
    await require_action(principal, Action.LOOKUP_CUSTOMER,
                   Resource(type="customer", id=customer_ref or "unknown", purpose=body.purpose), audit,
                   {"purpose": body.purpose, "result_count": len(rows), "same_branch": same_branch})
    statuses = []
    for row in rows:
        latest = await _latest_status(db, row.sk_id_curr)
        statuses.append(latest.status if latest else "submitted")
    return {"citizen_id_masked": mask_citizen_id(body.citizen_id[-3:]), "found": customer_ref is not None,
            "applications": len(rows), "statuses": statuses, "same_branch": same_branch}
