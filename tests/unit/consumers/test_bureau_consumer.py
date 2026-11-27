"""Tests for ExternalBureauService CDC filtering and reliable delivery."""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from entrypoints.bureau_consumer import ExternalBureauService, TransientLookupFailure


class FakeMessage:
    def __init__(self, value, *, key=b"source-key", headers=None, error=None):
        self._value = value
        self._key = key
        self._headers = headers or []
        self._error = error

    def value(self):
        return self._value

    def key(self):
        return self._key

    def headers(self):
        return self._headers

    def error(self):
        return self._error

    def topic(self):
        return "source-topic"

    def partition(self):
        return 2

    def offset(self):
        return 41


def cdc_value(op="c", sk_id_curr=100001):
    return json.dumps({"payload": {"op": op, "after": {"sk_id_curr": sk_id_curr}}}).encode()


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setenv("ENRICHMENT_RETRY_BASE_S", "0")
    with patch("entrypoints.bureau_consumer.Consumer"), patch("entrypoints.bureau_consumer.Producer"):
        svc = ExternalBureauService()
    svc._semaphore = asyncio.Semaphore(1)
    svc.producer.flush.return_value = 0

    delivered = MagicMock()
    delivered.topic.return_value = svc.raw_topic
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

    @pytest.mark.parametrize(
        "message",
        [
            {"sk_id_curr": "100001"},
            {"payload": {"op": "u", "after": {"sk_id_curr": "100001"}}},
            {"payload": {"op": "d", "before": {"sk_id_curr": "100001"}, "after": None}},
        ],
    )
    def test_rejects_non_create_records(self, service, message):
        assert service._extract_sk_id_curr_from_cdc(message) is None

    def test_non_scalar_operation_is_a_non_debezium_skip(self, service):
        value = json.dumps({"payload": {"op": [], "after": {"sk_id_curr": 100001}}}).encode()

        assert service._classify_value(value) == ("skip", None, "non_debezium")


class TestFetchAndPrepareRawData:
    @patch("entrypoints.bureau_consumer.fetch_external_scores", new_callable=AsyncMock)
    @patch("entrypoints.bureau_consumer.fetch_bureau_by_loan_id", new_callable=AsyncMock)
    async def test_happy_path(self, mock_bureau, mock_ext, service):
        mock_bureau.return_value = {
            "bureau": [{"id": 1}],
            "bureau_balance": [{"bal": 100}],
            "sk_id_curr": 100001,
        }
        mock_ext.return_value = {"ext_source_1": 0.5, "ext_source_2": 0.6, "ext_source_3": 0.7}

        result = await service.fetch_and_prepare_raw_data("100001")

        assert result["sk_id_curr"] == "100001"
        assert result["external_scores"]["ext_source_1"] == 0.5
        assert "ts" in result

    @patch("entrypoints.bureau_consumer.fetch_bureau_by_loan_id", new_callable=AsyncMock)
    async def test_lookup_error_propagates(self, mock_bureau, service):
        mock_bureau.side_effect = TimeoutError("ClickHouse timeout")

        with pytest.raises(TimeoutError, match="ClickHouse timeout"):
            await service.fetch_and_prepare_raw_data("100001")


class TestProcessBatch:
    async def test_create_produces_then_commits_synchronously(self, service):
        service._process_single = AsyncMock(return_value=({"sk_id_curr": "100001"}, {"traceparent": "child"}))

        committed = await service._process_batch([FakeMessage(cdc_value(), headers=[("traceparent", b"parent")])])

        assert committed is True
        service.producer.produce.assert_called_once()
        assert service.producer.produce.call_args.kwargs["topic"] == service.raw_topic
        service.consumer.commit.assert_called_once_with(asynchronous=False)

    async def test_unrelated_binary_header_does_not_block_processing(self, service):
        service._process_single = AsyncMock(return_value=({"sk_id_curr": "100001"}, {}))
        message = FakeMessage(cdc_value(), headers=[("binary", b"\xff")])

        assert await service._process_batch([message]) is True
        service.consumer.commit.assert_called_once_with(asynchronous=False)

    @pytest.mark.parametrize(
        "value",
        [None, json.dumps({"sk_id_curr": "100001"}).encode(), cdc_value("u"), cdc_value("d")],
    )
    async def test_intentional_skip_commits_without_lookup(self, service, value):
        service._process_single = AsyncMock()

        committed = await service._process_batch([FakeMessage(value)])

        assert committed is True
        service._process_single.assert_not_awaited()
        service.producer.produce.assert_not_called()
        service.consumer.commit.assert_called_once_with(asynchronous=False)

    async def test_malformed_json_goes_to_dlq_with_original_record(self, service):
        original = b"not-json"
        message = FakeMessage(original, key=b"original-key", headers=[("traceparent", b"trace")])

        committed = await service._process_batch([message])

        assert committed is True
        call = service.producer.produce.call_args.kwargs
        assert call["topic"] == service.dlq_topic
        assert call["key"] == b"original-key"
        assert call["value"] == original
        headers = dict(call["headers"])
        assert headers["error_class"] == b"JSONDecodeError"
        assert headers["attempts"] == b"1"
        assert headers["source_topic"] == b"source-topic"
        assert headers["traceparent"] == b"trace"

    async def test_invalid_sk_id_goes_directly_to_dlq(self, service):
        service._process_single = AsyncMock()

        await service._process_batch([FakeMessage(cdc_value(sk_id_curr="not-a-number"))])

        service._process_single.assert_not_awaited()
        headers = dict(service.producer.produce.call_args.kwargs["headers"])
        assert headers["error_class"] == b"ValueError"
        assert headers["attempts"] == b"1"

    async def test_transient_lookup_retries_then_succeeds(self, service):
        service._process_single = AsyncMock(
            side_effect=[TimeoutError("slow"), ConnectionError("down"), ({"sk_id_curr": "100001"}, {})]
        )

        committed = await service._process_batch([FakeMessage(cdc_value())])

        assert committed is True
        assert service._process_single.await_count == 3
        assert service.producer.produce.call_args.kwargs["topic"] == service.raw_topic

    async def test_warehouse_outage_is_retried_not_dead_lettered(self, service):
        service._process_single = AsyncMock(side_effect=TimeoutError("slow"))

        with pytest.raises(TransientLookupFailure):
            await service._process_batch([FakeMessage(cdc_value())])

        assert service._process_single.await_count == 3
        service.producer.produce.assert_not_called()
        service.consumer.commit.assert_not_called()

    async def test_delivery_failure_does_not_commit(self, service):
        service._process_single = AsyncMock(return_value=({"sk_id_curr": "100001"}, {}))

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
