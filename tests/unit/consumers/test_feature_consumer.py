"""Tests for DWHFeaturesService CDC filtering and reliable delivery."""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from entrypoints.feature_consumer import DWHFeaturesService, TransientLookupFailure


class FakeMessage:
    def __init__(self, value, *, key=b"source-key", headers=None):
        self._value = value
        self._key = key
        self._headers = headers or []

    def value(self):
        return self._value

    def key(self):
        return self._key

    def headers(self):
        return self._headers

    def error(self):
        return None

    def topic(self):
        return "source-topic"

    def partition(self):
        return 1

    def offset(self):
        return 8


def cdc_value(op="c", sk_id_curr=100001):
    return json.dumps({"payload": {"op": op, "after": {"sk_id_curr": sk_id_curr}}}).encode()


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setenv("ENRICHMENT_RETRY_BASE_S", "0")
    with patch("entrypoints.feature_consumer.Consumer"), patch("entrypoints.feature_consumer.Producer"):
        svc = DWHFeaturesService()
    svc._semaphore = asyncio.Semaphore(1)
    svc.producer.flush.return_value = 0

    delivered = MagicMock()
    delivered.topic.return_value = svc.sink_topic
    delivered.partition.return_value = 0
    delivered.offset.return_value = 1

    def acknowledge(*args, **kwargs):
        kwargs["callback"](None, delivered)

    svc.producer.produce.side_effect = acknowledge
    return svc


class TestExtractSkIdCurrFromCdc:
    @pytest.mark.parametrize("op", ["c", "r"])
    def test_accepts_debezium_create_and_snapshot(self, service, op):
        message = {"payload": {"op": op, "after": {"sk_id_curr": 200002}}}
        assert service._extract_sk_id_curr_from_cdc(message) == "200002"

    def test_plain_message_is_not_debezium(self, service):
        assert service._extract_sk_id_curr_from_cdc({"sk_id_curr": "100001"}) is None

    def test_non_scalar_operation_is_a_non_debezium_skip(self, service):
        value = json.dumps({"payload": {"op": {}, "after": {"sk_id_curr": 100001}}}).encode()

        assert service._classify_value(value) == ("skip", None, "non_debezium")


class TestProcessLoanApplication:
    @patch("entrypoints.feature_consumer.get_table_columns")
    @patch("entrypoints.feature_consumer.fetch_all_by_sk_id_curr", new_callable=AsyncMock)
    async def test_happy_path(self, mock_fetch, mock_cols, service):
        mock_fetch.return_value = {"mart_previous_application": [{"col_a": 1.0, "sk_id_curr": 100}]}
        mock_cols.return_value = ["sk_id_curr", "col_a"]

        with patch("entrypoints.feature_consumer.MART_TABLES", ["mart_previous_application"]):
            result = await service.process_loan_application("100")

        assert result["sk_id_curr"] == "100"
        assert result["col_a"] == 1.0
        assert "ts" in result

    @patch("entrypoints.feature_consumer.fetch_all_by_sk_id_curr", new_callable=AsyncMock)
    async def test_lookup_error_propagates(self, mock_fetch, service):
        mock_fetch.side_effect = TimeoutError("DWH down")

        with pytest.raises(TimeoutError, match="DWH down"):
            await service.process_loan_application("100")


class TestProcessBatch:
    async def test_snapshot_produces_then_commits_synchronously(self, service):
        service._process_single = AsyncMock(return_value=({"sk_id_curr": "100001"}, {}))

        committed = await service._process_batch([FakeMessage(cdc_value("r"))])

        assert committed is True
        assert service.producer.produce.call_args.kwargs["topic"] == service.sink_topic
        service.consumer.commit.assert_called_once_with(asynchronous=False)

    async def test_unrelated_binary_header_does_not_block_processing(self, service):
        service._process_single = AsyncMock(return_value=({"sk_id_curr": "100001"}, {}))
        message = FakeMessage(cdc_value(), headers=[("binary", b"\xff")])

        assert await service._process_batch([message]) is True
        service.consumer.commit.assert_called_once_with(asynchronous=False)

    async def test_update_is_skipped_and_committed(self, service):
        service._process_single = AsyncMock()

        committed = await service._process_batch([FakeMessage(cdc_value("u"))])

        assert committed is True
        service._process_single.assert_not_awaited()
        service.producer.produce.assert_not_called()
        service.consumer.commit.assert_called_once_with(asynchronous=False)

    async def test_malformed_json_goes_to_dlq(self, service):
        original = b"{broken"

        committed = await service._process_batch([FakeMessage(original, key=b"key")])

        assert committed is True
        call = service.producer.produce.call_args.kwargs
        assert call["topic"] == service.dlq_topic
        assert call["key"] == b"key"
        assert call["value"] == original
        assert dict(call["headers"])["error_class"] == b"JSONDecodeError"

    async def test_permanent_lookup_error_goes_to_dlq_without_retry(self, service):
        service._process_single = AsyncMock(side_effect=ValueError("bad result"))

        committed = await service._process_batch([FakeMessage(cdc_value())])

        assert committed is True
        service._process_single.assert_awaited_once()
        headers = dict(service.producer.produce.call_args.kwargs["headers"])
        assert headers["attempts"] == b"1"
        assert headers["error_class"] == b"ValueError"

    async def test_dlq_delivery_failure_does_not_commit(self, service):
        service._process_single = AsyncMock(side_effect=ValueError("bad result"))

        def fail_delivery(*args, **kwargs):
            kwargs["callback"](RuntimeError("broker rejected"), MagicMock())

        service.producer.produce.side_effect = fail_delivery

        committed = await service._process_batch([FakeMessage(cdc_value())])

        assert committed is False
        service.consumer.commit.assert_not_called()


async def test_run_stops_before_polling_past_failed_batch(service):
    service.consumer.consume.return_value = [FakeMessage(cdc_value())]
    service._process_batch = AsyncMock(return_value=False)

    with pytest.raises(RuntimeError, match="not safely committed"):
        await service.run()

    service.consumer.consume.assert_called_once()


async def test_warehouse_outage_is_retried_not_dead_lettered(service):
    service.max_attempts = 2
    service.retry_base_s = 0
    service._process_single = AsyncMock(side_effect=TimeoutError("DWH down"))

    with pytest.raises(TransientLookupFailure):
        await service._process_batch([FakeMessage(cdc_value())])

    assert service._process_single.await_count == 2
    service.producer.produce.assert_not_called()
    service.consumer.commit.assert_not_called()


async def test_run_rewinds_and_replays_the_batch_after_an_outage(service):
    message = FakeMessage(cdc_value())
    service.consumer.consume.side_effect = [[message], [message], KeyboardInterrupt()]
    service._process_batch = AsyncMock(side_effect=[TransientLookupFailure("down"), True])

    with patch("entrypoints.feature_consumer.asyncio.sleep", new=AsyncMock()) as sleep:
        await service.run()

    sleep.assert_awaited_once_with(1.0)
    seek = service.consumer.seek.call_args.args[0]
    assert (seek.topic, seek.partition, seek.offset) == ("source-topic", 1, 8)
    assert service._process_batch.await_count == 2


async def test_clickhouse_memory_limit_is_replayed_not_dead_lettered(service):
    from clickhouse_connect.driver.exceptions import DatabaseError

    service.max_attempts = 1
    service._process_single = AsyncMock(side_effect=DatabaseError("Code: 241. DB::Exception: memory limit"))

    with pytest.raises(TransientLookupFailure):
        await service._process_batch([FakeMessage(cdc_value())])

    service.producer.produce.assert_not_called()


async def test_clickhouse_unknown_table_is_dead_lettered(service):
    from clickhouse_connect.driver.exceptions import DatabaseError

    service._process_single = AsyncMock(side_effect=DatabaseError("Code: 60. DB::Exception: UNKNOWN_TABLE"))

    assert await service._process_batch([FakeMessage(cdc_value())]) is True
    service._process_single.assert_awaited_once()
    service.producer.produce.assert_called_once()
