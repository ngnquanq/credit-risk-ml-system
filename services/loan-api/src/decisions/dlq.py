"""Dead-letter headers for records the decision recorder cannot process (E5, E8).

Same header set as the enrichment DLQ (``bureau_consumer._dlq_headers``) so one replay script reads both:
``error``, ``error_class``, ``source_topic``, ``source_partition``, ``source_offset``, ``consumer_group``,
``failed_at``, plus the trace headers of the original record.
"""

from __future__ import annotations

from datetime import datetime, timezone

TRACE_HEADERS = frozenset({"traceparent", "tracestate", "baggage"})


def dlq_headers(msg, error: Exception, consumer_group: str, now: datetime | None = None) -> list[tuple[str, bytes]]:
    trace = [
        (key, value.encode("utf-8") if isinstance(value, str) else value)
        for key, value in (msg.headers() or [])
        if key.lower() in TRACE_HEADERS and value is not None
    ]
    failed_at = (now or datetime.now(timezone.utc)).isoformat()
    return trace + [
        ("error", str(error)[:1000].encode("utf-8")),
        ("error_class", type(error).__name__.encode("utf-8")),
        ("source_topic", msg.topic().encode("utf-8")),
        ("source_partition", str(msg.partition()).encode("ascii")),
        ("source_offset", str(msg.offset()).encode("ascii")),
        ("consumer_group", consumer_group.encode("utf-8")),
        ("failed_at", failed_at.encode("ascii")),
    ]
