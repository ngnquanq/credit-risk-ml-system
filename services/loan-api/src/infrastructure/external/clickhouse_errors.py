"""Classify ClickHouse lookup failures as transient (replay after a pause) or permanent (dead-letter)."""

from __future__ import annotations

import re

from clickhouse_connect.driver.exceptions import InterfaceError, OperationalError

TRANSIENT_LOOKUP_ERRORS = (TimeoutError, ConnectionError, OSError, InterfaceError, OperationalError)

# Server error codes that mean "try again later", not "this record is bad".
TRANSIENT_CLICKHOUSE_CODES = frozenset({
    159,  # TIMEOUT_EXCEEDED
    202,  # TOO_MANY_SIMULTANEOUS_QUERIES
    209,  # SOCKET_TIMEOUT
    210,  # NETWORK_ERROR
    241,  # MEMORY_LIMIT_EXCEEDED
})
_CODE = re.compile(r"\bCode:\s*(\d+)\b")


def clickhouse_error_code(exc: BaseException) -> int | None:
    """The server error code of a clickhouse_connect exception, from an attribute or its text."""
    for attr in ("code", "error_code"):
        value = getattr(exc, attr, None)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    match = _CODE.search(str(exc))
    return int(match.group(1)) if match else None


def is_transient_lookup_error(exc: BaseException) -> bool:
    if isinstance(exc, TRANSIENT_LOOKUP_ERRORS):
        return True
    return clickhouse_error_code(exc) in TRANSIENT_CLICKHOUSE_CODES
