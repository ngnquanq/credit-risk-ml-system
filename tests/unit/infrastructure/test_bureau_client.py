"""Tests for bureau_client.py ClickHouse query helpers."""

import queue
from unittest.mock import MagicMock, patch

import pytest

from infrastructure.external import bureau_client as mod
from infrastructure.external.bureau_client import (
    _query_dicts,
    fetch_bureau_by_loan_id,
    fetch_external_scores,
)


def _pool_with(*clients):
    pool = queue.Queue(maxsize=max(len(clients), 1))
    for client in clients:
        pool.put(client)
    return pool


class TestQueryDicts:
    def setup_method(self):
        mod._pool = None

    def test_returns_list_of_dicts(self):
        mock_client = MagicMock()
        mock_result = MagicMock()
        mock_result.column_names = ["SK_ID_CURR", "AMOUNT"]
        mock_result.result_rows = [(100, 5000.0), (101, 6000.0)]
        mock_client.query.return_value = mock_result
        mod._pool = _pool_with(mock_client)

        result = _query_dicts(
            "SELECT `SK_ID_CURR`, `AMOUNT` FROM bureau WHERE SK_ID_CURR = {sk_id_curr:Int256}",
            {"sk_id_curr": 100},
        )

        assert len(result) == 2
        assert result[0] == {"sk_id_curr": 100, "amount": 5000.0}
        mock_client.query.assert_called_once_with(
            "SELECT `SK_ID_CURR`, `AMOUNT` FROM bureau WHERE SK_ID_CURR = {sk_id_curr:Int256}",
            parameters={"sk_id_curr": 100},
        )

    def test_lowercases_column_names(self):
        mock_client = MagicMock()
        mock_result = MagicMock()
        mock_result.column_names = ["SK_ID_CURR", "CREDIT_ACTIVE"]
        mock_result.result_rows = [(1, "Active")]
        mock_client.query.return_value = mock_result
        mod._pool = _pool_with(mock_client)

        result = _query_dicts("SELECT *")
        assert "sk_id_curr" in result[0]
        assert "credit_active" in result[0]

    def test_empty_result(self):
        mock_client = MagicMock()
        mock_result = MagicMock()
        mock_result.column_names = ["A"]
        mock_result.result_rows = []
        mock_client.query.return_value = mock_result
        mod._pool = _pool_with(mock_client)

        assert _query_dicts("SELECT *") == []


class TestPoolAndSchemaRecovery:
    @patch("infrastructure.external.bureau_client.clickhouse_connect.get_client")
    def test_failed_pool_initialization_is_retryable(self, mock_get_client):
        mock_get_client.side_effect = ConnectionError("ClickHouse unavailable")
        mod._pool = None

        with pytest.raises(ConnectionError, match="unavailable"):
            mod._init_pool()

        assert mod._pool is None

    @patch("infrastructure.external.bureau_client._query")
    def test_empty_schema_result_is_not_cached(self, mock_query):
        empty = MagicMock(result_rows=[])
        available = MagicMock(result_rows=[("SK_ID_CURR",)])
        mock_query.side_effect = [empty, available]
        mod._schema_cache = {}

        assert mod.get_table_columns("bureau") == []
        assert mod.get_table_columns("bureau") == ["SK_ID_CURR"]
        assert mock_query.call_count == 2


class TestFetchBureauByLoanId:
    @patch("infrastructure.external.bureau_client.get_table_columns")
    @patch("infrastructure.external.bureau_client._query_dicts")
    async def test_returns_bureau_and_balance(self, mock_query, mock_columns):
        mock_columns.side_effect = lambda table: {
            "bureau": ["SK_ID_CURR", "SK_ID_BUREAU", "AMT_CREDIT_SUM"],
            "bureau_balance": ["SK_ID_BUREAU", "MONTHS_BALANCE", "STATUS"],
        }[table]
        mock_query.side_effect = [
            [{"sk_id_curr": 100, "sk_id_bureau": 1}],
            [{"sk_id_bureau": 1, "months_balance": -1}],
        ]
        result = await fetch_bureau_by_loan_id(100)

        assert result["sk_id_curr"] == 100
        assert len(result["bureau"]) == 1
        assert len(result["bureau_balance"]) == 1
        for call in mock_query.call_args_list:
            assert "SELECT *" not in call.args[0].upper()
        assert mock_query.call_args_list[0].args[1] == {"sk_id_curr": 100}
        assert mock_query.call_args_list[1].args[1] == {"bureau_ids": [1]}

    @patch("infrastructure.external.bureau_client.get_table_columns", return_value=["SK_ID_CURR"])
    @patch("infrastructure.external.bureau_client._query_dicts")
    async def test_no_bureau_ids_skips_balance(self, mock_query, _mock_columns):
        mock_query.return_value = []
        result = await fetch_bureau_by_loan_id(999)

        assert result["bureau"] == []
        assert result["bureau_balance"] == []
        mock_query.assert_called_once()

    @patch("infrastructure.external.bureau_client.get_table_columns", return_value=["SK_ID_CURR", "SK_ID_BUREAU"])
    @patch("infrastructure.external.bureau_client._query_dicts")
    async def test_multiple_bureau_ids(self, mock_query, _mock_columns):
        mock_query.side_effect = [
            [
                {"sk_id_curr": 100, "sk_id_bureau": 1},
                {"sk_id_curr": 100, "sk_id_bureau": 2},
            ],
            [{"sk_id_bureau": 1, "months_balance": 0}],
        ]
        result = await fetch_bureau_by_loan_id(100)
        assert len(result["bureau"]) == 2


class TestFetchExternalScores:
    @patch("infrastructure.external.bureau_client.get_table_columns", return_value=["SK_ID_CURR", "EXT_SOURCE_1"])
    @patch("infrastructure.external.bureau_client._query_dicts")
    async def test_returns_first_row(self, mock_query, _mock_columns):
        mock_query.return_value = [{"ext_source_1": 0.5, "ext_source_2": 0.6}]
        result = await fetch_external_scores(100)
        assert result["ext_source_1"] == 0.5
        assert "SELECT *" not in mock_query.call_args.args[0].upper()
        assert mock_query.call_args.args[1] == {"sk_id_curr": 100}

    @patch("infrastructure.external.bureau_client.get_table_columns", return_value=["SK_ID_CURR"])
    @patch("infrastructure.external.bureau_client._query_dicts")
    async def test_empty_returns_empty_dict(self, mock_query, _mock_columns):
        mock_query.return_value = []
        result = await fetch_external_scores(100)
        assert result == {}
