"""
Database configuration and session management.
Uses async SQLAlchemy for high-performance database operations.
"""

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
try:
    # SQLAlchemy 2.x
    from sqlalchemy.ext.asyncio import async_sessionmaker  # type: ignore
except Exception:  # pragma: no cover
    # SQLAlchemy 1.4 fallback
    from sqlalchemy.orm import sessionmaker as _sessionmaker  # type: ignore

    def async_sessionmaker(*args, **kwargs):  # type: ignore
        return _sessionmaker(*args, **kwargs)
import asyncio
from typing import AsyncGenerator
from loguru import logger
from .config import settings
from .dbtls import connect_args

from infrastructure.persistence.models.base import Base


# Create async engine
engine = create_async_engine(
    settings.database_url,
    pool_size=settings.database_pool_size,
    max_overflow=settings.database_max_overflow,
    pool_timeout=settings.database_pool_timeout,
    echo=settings.debug,  # Log SQL queries in debug mode
    future=True,
    pool_pre_ping=True,
    # Safety net: PostgreSQL ends any transaction left idle for 60 s, so a request that dies mid-way
    # can never hold locks indefinitely (seen locally: TRUNCATE blocked behind an idle transaction).
    connect_args={
        "server_settings": {"idle_in_transaction_session_timeout": "60000"},
        **connect_args(settings.ops_db_sslmode, settings.ops_db_sslrootcert),
    },
)

# Create async session factory
AsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """
    Dependency function that yields database sessions.
    
    Usage in FastAPI:
        @app.get("/items")
        async def get_items(db: AsyncSession = Depends(get_db)):
            # Use db session here
    """
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except BaseException as e:
            # BaseException: a cancelled request (client gone) raises CancelledError, which is not an
            # Exception; it must still roll back. shield() keeps the cleanup from being cancelled too.
            await asyncio.shield(session.rollback())
            if isinstance(e, Exception) and not getattr(e, "status_code", None):
                logger.error(f"Database error occurred: {e}")
            raise
        finally:
            await asyncio.shield(session.close())


async def init_db() -> None:
    """Initialize database tables."""
    try:
        async with engine.begin() as conn:
            # Import all models to register with metadata
            from infrastructure.persistence.models import sqlalchemy_models  # noqa

            await conn.run_sync(Base.metadata.create_all)
            logger.info("Database tables initialized successfully")
    except Exception as e:
        logger.error(f"Failed to initialize database: {e}")
        raise


# Indexes the code relies on for correctness (not speed), checked on PostgreSQL where the migrations create them.
REQUIRED_INDEXES = {"application_status_log": ("uq_status_log_one_automated_decision",)}


def missing_required_indexes(inspector, present_tables) -> list[str]:
    missing: list[str] = []
    for table, names in REQUIRED_INDEXES.items():
        if table not in present_tables:
            continue
        have = {index["name"]: index for index in inspector.get_indexes(table)}
        # These are uniqueness guarantees, so a same-named non-unique index does not count.
        missing.extend(f"{table}#{name}" for name in names if name not in have or not have[name].get("unique"))
    return missing


def missing_schema_objects(sync_conn) -> list[str]:
    """Tables and columns the ORM declares but the database lacks, as "table" or "table.column".

    create_all adds a missing table and never a missing column, so a database that missed a migration
    starts normally and fails on the first query that touches the column. Run through ``run_sync``.
    """
    from sqlalchemy import inspect

    from infrastructure.persistence.models import sqlalchemy_models  # noqa: F401  (registers the tables)

    inspector = inspect(sync_conn)
    present = set(inspector.get_table_names())
    missing: list[str] = []
    for table in Base.metadata.sorted_tables:
        if table.name not in present:
            missing.append(table.name)
            continue
        have = {column["name"] for column in inspector.get_columns(table.name)}
        missing.extend(f"{table.name}.{column.name}" for column in table.columns if column.name not in have)
    if sync_conn.dialect.name == "postgresql":
        missing.extend(missing_required_indexes(inspector, present))
    return missing


async def check_schema(strict: bool) -> list[str]:
    """Report schema drift at startup; with ``strict`` refuse to start (APP_SCHEMA_CHECK_STRICT)."""
    try:
        async with engine.connect() as conn:
            missing = await conn.run_sync(missing_schema_objects)
    except Exception as exc:
        # Reflection can fail on permissions or an unusual column type; that must not stop a non-strict start.
        logger.error(f"Database schema check could not run: {type(exc).__name__}: {exc}")
        if strict:
            raise
        return []
    if missing:
        logger.error(f"Database schema is behind the code, apply the migrations in services/loan-api/schema: {missing}")
        if strict:
            raise RuntimeError(f"Database schema is behind the code: {missing}")
    return missing


async def close_db() -> None:
    """Close database connections."""
    try:
        await engine.dispose()
        logger.info("Database connections closed successfully")
    except Exception as e:
        logger.error(f"Error closing database connections: {e}")
        raise
