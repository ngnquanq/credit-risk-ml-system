"""Headers on hc.decisions.dlq records match the enrichment DLQ so one replay script reads both."""

from datetime import datetime, timezone

from decisions.dlq import dlq_headers


class Msg:
    def topic(self):
        return "hc.scoring"

    def partition(self):
        return 3

    def offset(self):
        return 42

    def headers(self):
        return [("traceparent", b"00-abc"), ("ce_id", b"x"), ("baggage", "k=v")]


def test_headers_carry_error_and_source_position():
    now = datetime(2026, 11, 28, tzinfo=timezone.utc)
    headers = dict(dlq_headers(Msg(), ValueError("bad status"), "decision-recorder", now))

    assert headers["error"] == b"bad status"
    assert headers["error_class"] == b"ValueError"
    assert headers["source_topic"] == b"hc.scoring"
    assert headers["source_partition"] == b"3"
    assert headers["source_offset"] == b"42"
    assert headers["consumer_group"] == b"decision-recorder"
    assert headers["failed_at"] == b"2026-11-28T00:00:00+00:00"


def test_only_trace_headers_are_copied_and_the_error_is_bounded():
    headers = dlq_headers(Msg(), ValueError("x" * 5000), "g")
    names = [name for name, _ in headers]

    assert names.count("traceparent") == 1 and "ce_id" not in names
    assert dict(headers)["baggage"] == b"k=v"
    assert len(dict(headers)["error"]) == 1000


def test_same_header_names_as_the_enrichment_dlq():
    import re
    from pathlib import Path

    source = (Path(__file__).resolve().parents[3] / "services/loan-api/src/entrypoints/bureau_consumer.py").read_text()
    enrichment = set(re.findall(r'\("(\w+)", ', source[source.index("def _dlq_headers"):source.index("async def _process_single")]))
    ours = {name for name, _ in dlq_headers(Msg(), ValueError("e"), "g")} - {"traceparent", "baggage"}

    assert ours == enrichment - {"attempts"}
