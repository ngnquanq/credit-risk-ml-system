from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from core.database import get_db
from infrastructure.persistence.postgres_loan_repo import PostgresLoanRepository
from workflows.submit_loan import SubmitLoanWorkflow

from .security import get_principal
from domain.interfaces.loan_repository import LoanRepository
from functools import lru_cache

from audit.writer import AuditReader, AuditWriter, LoggingAuditWriter, PostgresAuditReader, PostgresAuditWriter

async def get_loan_repository(db: AsyncSession = Depends(get_db)) -> LoanRepository:
    """Dependency for LoanRepository."""
    return PostgresLoanRepository(db, insert_only=True)

async def get_submit_loan_workflow(
    repo: LoanRepository = Depends(get_loan_repository),
) -> SubmitLoanWorkflow:
    """Dependency for SubmitLoanWorkflow."""
    return SubmitLoanWorkflow(repo)


def _db_tls() -> dict:
    from core import settings
    from core.dbtls import connect_args

    return connect_args(settings.ops_db_sslmode, settings.ops_db_sslrootcert)


@lru_cache(maxsize=1)
def _audit_writer() -> AuditWriter:
    from core import settings

    if settings.audit_database_url is None:
        return LoggingAuditWriter()
    from sqlalchemy.ext.asyncio import create_async_engine

    return PostgresAuditWriter(create_async_engine(settings.audit_database_url.get_secret_value(), pool_size=settings.audit_pool_size,
                                                      max_overflow=settings.audit_max_overflow, pool_timeout=settings.database_pool_timeout,
                                                      connect_args=_db_tls()))


async def get_audit_writer() -> AuditWriter:
    """Dependency for the audit writer (E13)."""
    return _audit_writer()


@lru_cache(maxsize=1)
def _audit_reader() -> AuditReader | None:
    from core import settings

    if settings.audit_reader_database_url is None:
        return None
    from sqlalchemy.ext.asyncio import create_async_engine

    return PostgresAuditReader(create_async_engine(settings.audit_reader_database_url.get_secret_value(), pool_size=2, connect_args=_db_tls()))


async def get_audit_reader() -> AuditReader | None:
    """Dependency for reading the audit trail (auditor role only, E13)."""
    return _audit_reader()


async def get_profile_provider():
    """Dependency for internal customer factors (ADR-0013)."""
    from infrastructure.external.customer_profile import ClickHouseProfileProvider

    return ClickHouseProfileProvider()



@lru_cache(maxsize=1)
def _pii_cipher():
    from core import settings
    from identity import build_pii_cipher

    return build_pii_cipher(settings)


async def get_pii_cipher():
    """Field encryption and keyed hashing for applicant personal data (ADR-0014)."""
    return _pii_cipher()


async def get_identity_repository(db: AsyncSession = Depends(get_db), cipher=Depends(get_pii_cipher)):
    from identity.repository import IdentityRepository

    return IdentityRepository(db, cipher)


@lru_cache(maxsize=1)
def _document_store():
    from core import settings
    from infrastructure.storage.documents import DocumentStore

    return DocumentStore.from_settings(settings)


async def get_document_store():
    """Presigned uploads and existence checks for applicant documents."""
    return _document_store()


async def get_document_uploads(
    principal=Depends(get_principal),
    cipher=Depends(get_pii_cipher),
    store=Depends(get_document_store),
):
    from core import settings
    from .documents import DocumentUploads

    return DocumentUploads(cipher, store, settings.upload_max_bytes, principal.sub)
