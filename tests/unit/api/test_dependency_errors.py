"""Downstream unavailability maps to 503 with Retry-After; client and programming errors do not."""

import asyncio

import pytest
from sqlalchemy import exc as sa_exc

from core.errors import RETRY_AFTER_SECONDS, is_data_rejected, is_dependency_unavailable, is_unique_violation


class _Orig(Exception):
    def __init__(self, sqlstate=None):
        super().__init__("db")
        self.sqlstate = sqlstate


def _dbapi(cls, sqlstate=None):
    return cls("SELECT 1", {}, _Orig(sqlstate))


@pytest.mark.parametrize("error", [
    sa_exc.TimeoutError("QueuePool limit of size 10 overflow 20 reached"),
    _dbapi(sa_exc.OperationalError, "53300"),   # too many connections
    _dbapi(sa_exc.OperationalError, "57P01"),   # server shutting down
    _dbapi(sa_exc.OperationalError, None),      # connection refused, no SQLSTATE
    _dbapi(sa_exc.InterfaceError, None),
    asyncio.TimeoutError(),
    ConnectionResetError(),
    OSError("Name or service not known"),
])
def test_dependency_failures_are_unavailable(error):
    assert is_dependency_unavailable(error)


def test_botocore_errors_are_recognised_without_importing_botocore():
    error = type("EndpointConnectionError", (Exception,), {"__module__": "botocore.exceptions"})()
    assert is_dependency_unavailable(error)


@pytest.mark.parametrize("error", [
    ValueError("bad"),
    KeyError("x"),
    _dbapi(sa_exc.IntegrityError, "23514"),     # check constraint
    _dbapi(sa_exc.ProgrammingError, "42703"),   # undefined column: a bug
])
def test_bugs_and_constraint_errors_are_not_unavailable(error):
    assert not is_dependency_unavailable(error)


def test_check_violation_is_a_data_error_and_duplicate_key_a_conflict():
    check, unique = _dbapi(sa_exc.IntegrityError, "23514"), _dbapi(sa_exc.IntegrityError, "23505")
    assert is_data_rejected(check) and not is_unique_violation(check)
    assert is_unique_violation(unique) and not is_data_rejected(unique)


def test_retry_after_is_a_few_seconds():
    assert 1 <= RETRY_AFTER_SECONDS <= 30
