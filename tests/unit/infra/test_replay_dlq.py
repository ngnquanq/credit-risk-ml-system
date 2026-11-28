"""Unit tests for the enrichment DLQ replay filters."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace


SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "ops" / "replay_dlq.py"
SPEC = importlib.util.spec_from_file_location("replay_dlq", SCRIPT)
replay_dlq = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(replay_dlq)


class Message:
    def __init__(self, *, key=b"100001", value=b"{}", headers=None, offset=0, timestamp=0):
        self._key = key
        self._value = value
        self._headers = headers or []
        self._offset = offset
        self._timestamp = timestamp

    def key(self):
        return self._key

    def value(self):
        return self._value

    def headers(self):
        return self._headers

    def error(self):
        return None

    def partition(self):
        return 0

    def offset(self):
        return self._offset

    def timestamp(self):
        return 0, self._timestamp


class FakeConsumer:
    def __init__(self, messages):
        self.messages = list(messages)
        self.closed = False

    def assign(self, assignments):
        self.assignments = assignments

    def poll(self, _timeout):
        return self.messages.pop(0)

    def pause(self, partitions):
        self.paused = partitions

    def close(self):
        self.closed = True


class FakeProducer:
    def __init__(self, delivery_error=None):
        self.calls = []
        self.delivery_error = delivery_error

    def produce(self, **kwargs):
        self.calls.append(kwargs)
        kwargs["callback"](self.delivery_error, None)

    def poll(self, _timeout):
        return None

    def flush(self):
        return 0


def replay_args(**overrides):
    values = {
        "apply": False,
        "start": None,
        "end": None,
        "error_class": None,
        "sk_id": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def replay_record(*, offset=0, timestamp=0, source_topic=b"hc.applications.public.loan_applications"):
    return Message(
        key=b"original-key",
        value=b'{"payload":{"op":"c","after":{"sk_id_curr":"100001"}}}',
        offset=offset,
        timestamp=timestamp,
        headers=[
            ("error_class", b"TimeoutError"),
            ("source_topic", source_topic),
            ("source_partition", b"2"),
            ("traceparent", b"trace"),
        ],
    )


def install_fakes(monkeypatch, messages, producer=None):
    consumer = FakeConsumer(messages)
    monkeypatch.setattr(replay_dlq, "Consumer", lambda _config: consumer)
    monkeypatch.setattr(replay_dlq, "partition_ranges", lambda _consumer, _topic: [(0, 0, len(messages))])
    if producer is not None:
        monkeypatch.setattr(replay_dlq, "Producer", lambda _config: producer)
    return consumer


def test_topic_comes_from_contract_when_env_is_absent(monkeypatch):
    monkeypatch.delenv("TOPIC_ENRICHMENT_DLQ", raising=False)

    assert replay_dlq.topic_from_environment() == "hc.enrichment.dlq"


def test_error_class_and_sk_id_filters_must_both_match():
    message = Message(headers=[("error_class", b"TimeoutError")])

    assert replay_dlq.matches_filters(message, "TimeoutError", "100001") is True
    assert replay_dlq.matches_filters(message, "ValueError", "100001") is False
    assert replay_dlq.matches_filters(message, "TimeoutError", "999999") is False


def test_sk_id_falls_back_to_original_debezium_value():
    message = Message(
        key=None,
        value=b'{"payload":{"op":"c","after":{"sk_id_curr":123}}}',
    )

    assert replay_dlq.record_sk_id(message) == "123"


def test_sk_id_is_read_from_debezium_key():
    message = Message(
        key=b'{"payload":{"sk_id_curr":"123"}}',
        value=b"{}",
    )

    assert replay_dlq.record_sk_id(message) == "123"


def test_only_trace_headers_are_republished():
    message = Message(headers=[("traceparent", b"trace"), ("error", b"failure"), ("baggage", b"bag")])

    assert replay_dlq.trace_headers(message) == [("traceparent", b"trace"), ("baggage", b"bag")]


def test_parse_timestamp_treats_naive_value_as_utc():
    assert replay_dlq.parse_timestamp("2026-11-27T00:00:00") == replay_dlq.parse_timestamp(
        "2026-11-27T00:00:00Z"
    )


def test_dry_run_scans_without_constructing_a_producer(monkeypatch):
    consumer = install_fakes(monkeypatch, [replay_record()])
    monkeypatch.setattr(replay_dlq, "Producer", lambda _config: (_ for _ in ()).throw(AssertionError("producer used")))

    result = replay_dlq.replay(replay_args())

    assert result["mode"] == "dry-run"
    assert result["scanned"] == 1
    assert result["matched"] == 1
    assert result["replayed"] == 0
    assert consumer.closed is True


def test_apply_scans_snapshot_and_filters_each_out_of_order_timestamp(monkeypatch):
    messages = [
        replay_record(offset=0, timestamp=10),
        replay_record(offset=1, timestamp=30),
        replay_record(offset=2, timestamp=20),
    ]
    producer = FakeProducer()
    install_fakes(monkeypatch, messages, producer)

    result = replay_dlq.replay(replay_args(apply=True, start=0, end=25))

    assert result["scanned"] == 3
    assert result["matched"] == 2
    assert result["outside_time_range"] == 1
    assert result["replayed"] == 2
    assert [call["partition"] for call in producer.calls] == [2, 2]
    assert [call["key"] for call in producer.calls] == [b"original-key", b"original-key"]
    assert all(call["value"] == messages[0].value() for call in producer.calls)


def test_invalid_source_topic_is_counted_and_never_replayed(monkeypatch):
    producer = FakeProducer()
    install_fakes(monkeypatch, [replay_record(source_topic=b"unexpected.topic")], producer)

    result = replay_dlq.replay(replay_args(apply=True))

    assert result["matched"] == 1
    assert result["invalid_destination"] == 1
    assert result["replayed"] == 0
    assert producer.calls == []


def test_apply_raises_when_delivery_callback_reports_failure(monkeypatch):
    producer = FakeProducer(delivery_error=RuntimeError("delivery failed"))
    install_fakes(monkeypatch, [replay_record()], producer)

    try:
        replay_dlq.replay(replay_args(apply=True))
    except RuntimeError as error:
        assert "delivery_failures=1" in str(error)
    else:
        raise AssertionError("delivery failure was ignored")


def decision_record(source_topic=b"hc.scoring", sk_id="100002", partition=b"1", offset=0):
    return Message(
        offset=offset,
        key=sk_id.encode(),
        value=('{"sk_id_curr": "%s", "status": "approved"}' % sk_id).encode(),
        headers=[
            ("error", b"bad shape"),
            ("error_class", b"ValueError"),
            ("source_topic", source_topic),
            ("source_partition", partition),
            ("source_offset", b"9"),
            ("consumer_group", b"decision-recorder"),
            ("failed_at", b"2026-11-28T00:00:00+00:00"),
            ("traceparent", b"trace"),
        ],
    )


def test_decisions_target_comes_from_the_topic_contract(monkeypatch):
    monkeypatch.delenv("TOPIC_DECISIONS_DLQ", raising=False)

    topic, sources = replay_dlq.dlq_target("decisions")

    assert topic == "hc.decisions.dlq"
    assert sources == {"hc.scoring", "hc.scoring.dlq", "hc.feature_timeout"}


def test_decisions_dry_run_counts_and_never_builds_a_producer(monkeypatch):
    install_fakes(monkeypatch, [decision_record()])
    monkeypatch.setattr(replay_dlq, "Producer", lambda _config: (_ for _ in ()).throw(AssertionError("producer used")))

    result = replay_dlq.replay(replay_args(dlq="decisions"))

    assert result["mode"] == "dry-run"
    assert result["topic"] == "hc.decisions.dlq"
    assert (result["matched"], result["replayed"]) == (1, 0)


def test_decisions_apply_republishes_to_the_source_topic_from_the_header(monkeypatch):
    producer = FakeProducer()
    install_fakes(monkeypatch, [decision_record(), decision_record(source_topic=b"hc.feature_timeout", offset=1)], producer)

    result = replay_dlq.replay(replay_args(dlq="decisions", apply=True))

    assert result["replayed"] == 2
    assert [call["topic"] for call in producer.calls] == ["hc.scoring", "hc.feature_timeout"]
    assert all(call["partition"] == 1 for call in producer.calls)
    assert producer.calls[0]["headers"] == [("traceparent", b"trace")]


def test_decisions_replay_refuses_topics_outside_the_decision_path(monkeypatch):
    producer = FakeProducer()
    cdc = b"hc.applications.public.loan_applications"
    install_fakes(monkeypatch, [decision_record(source_topic=cdc), decision_record(source_topic=b"other", offset=1)], producer)

    result = replay_dlq.replay(replay_args(dlq="decisions", apply=True))

    assert result["invalid_destination"] == 2
    assert producer.calls == []


def test_enrichment_replay_still_refuses_decision_topics(monkeypatch):
    producer = FakeProducer()
    install_fakes(monkeypatch, [decision_record()], producer)

    result = replay_dlq.replay(replay_args(apply=True))

    assert result["topic"] == "hc.enrichment.dlq"
    assert result["invalid_destination"] == 1
    assert producer.calls == []


def test_sk_id_filter_reads_flat_decision_values():
    message = Message(key=None, value=b'{"sk_id_curr": "100002", "status": "approved"}')

    assert replay_dlq.record_sk_id(message) == "100002"
