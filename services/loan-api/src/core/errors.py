"""Downstream unavailability is a 503 with Retry-After, never an unhandled 500.

A dependency is unavailable when the database refuses or loses a connection (pool exhausted, too many clients,
server restarting, network), when a call to it times out, or when a socket-level error occurs. Programming errors
and constraint violations are not: those stay 500 (and are logged) or are mapped to a client error where the
caller can fix the request.
"""

from __future__ import annotations

import asyncio

from sqlalchemy import exc as sa_exc

RETRY_AFTER_SECONDS = 5
# PostgreSQL SQLSTATE classes: 08 connection exception, 53 insufficient resources (53300 too many connections),
# 57 operator intervention (57P01 admin shutdown, 57P03 cannot connect now), 58 system error.
_UNAVAILABLE_SQLSTATE_CLASSES = ("08", "53", "57", "58")


def _sqlstate(exc: BaseException) -> str | None:
    orig = getattr(exc, "orig", None)
    for candidate in (orig, getattr(orig, "__cause__", None), exc):
        code = getattr(candidate, "sqlstate", None) or getattr(candidate, "pgcode", None)
        if code:
            return str(code)
    return None


def is_dependency_unavailable(exc: BaseException) -> bool:
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError, ConnectionError)):
        return True
    if isinstance(exc, sa_exc.TimeoutError):  # QueuePool limit reached while waiting for a connection
        return True
    if isinstance(exc, sa_exc.DBAPIError):
        if exc.connection_invalidated or isinstance(exc, (sa_exc.OperationalError, sa_exc.InterfaceError)):
            state = _sqlstate(exc)
            return state is None or state.startswith(_UNAVAILABLE_SQLSTATE_CLASSES)
        state = _sqlstate(exc)
        return bool(state and state.startswith(_UNAVAILABLE_SQLSTATE_CLASSES))
    if isinstance(exc, OSError):
        return True
    # The key service (KMS through boto3) is imported lazily, so it is recognised by module, not by class.
    return type(exc).__module__.split(".")[0] == "botocore"


def is_unique_violation(exc: BaseException) -> bool:
    return isinstance(exc, sa_exc.IntegrityError) and _sqlstate(exc) == "23505"


def is_data_rejected(exc: BaseException) -> bool:
    """Check, not-null, foreign-key or value errors from the database: the request data was not acceptable."""
    return isinstance(exc, (sa_exc.IntegrityError, sa_exc.DataError)) and not is_unique_violation(exc)
