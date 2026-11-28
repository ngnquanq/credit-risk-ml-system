"""ClickHouse errors that mean overload or network trouble are transient; schema errors are permanent."""

import pytest
from clickhouse_connect.driver.exceptions import DatabaseError

from infrastructure.external.clickhouse_errors import clickhouse_error_code, is_transient_lookup_error


def _error(code, name):
    return DatabaseError(f"HTTPDriver returned response code 500\n Code: {code}. DB::Exception: {name} (x)")


@pytest.mark.parametrize("code,name", [(241, "MEMORY_LIMIT_EXCEEDED"), (202, "TOO_MANY_SIMULTANEOUS_QUERIES"),
                                        (159, "TIMEOUT_EXCEEDED"), (209, "SOCKET_TIMEOUT"), (210, "NETWORK_ERROR")])
def test_overload_and_network_codes_are_transient(code, name):
    assert clickhouse_error_code(_error(code, name)) == code
    assert is_transient_lookup_error(_error(code, name))


@pytest.mark.parametrize("code,name", [(60, "UNKNOWN_TABLE"), (47, "UNKNOWN_IDENTIFIER"), (62, "SYNTAX_ERROR")])
def test_other_database_errors_stay_permanent(code, name):
    assert not is_transient_lookup_error(_error(code, name))


def test_plain_errors_are_permanent_and_connection_errors_transient():
    assert not is_transient_lookup_error(ValueError("bad"))
    assert is_transient_lookup_error(ConnectionError("down"))
    assert is_transient_lookup_error(TimeoutError("slow"))
