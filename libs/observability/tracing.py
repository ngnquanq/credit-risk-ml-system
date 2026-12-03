"""One trace per loan application, across services that share no HTTP request.

The API, Debezium, Flink, the consumers, Feast, scoring and the decision recorder hand an application on through the database
and Kafka. Debezium and Flink carry no trace headers, so a ``traceparent`` cannot travel the whole way. Every service therefore
derives the same trace id from the application key (``sk_id_curr``, the internal join key) and parents its span on that
context. The id is a SHA-256 of the key: it reveals no personal data, and the key itself is not written to it.

    from observability.tracing import application_context
    with tracer.start_as_current_span("scoring.inference", context=application_context(sk_id_curr)):
        ...

A ``traceparent`` that arrives in a message from another trace is not followed; ``join_application_trace`` keeps it as a span
link instead, so one application is one trace and the earlier hop is still reachable. The sampler decides from the trace id, so
every service with the same ``OTEL_TRACES_SAMPLER_ARG`` keeps or drops the whole application together.
The spans hang under a synthetic, never exported root (the context below), which Jaeger shows as a missing parent.
Only the OpenTelemetry API is needed here, no SDK.
"""

import hashlib
from typing import Mapping, Optional, Tuple

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.propagate import extract
from opentelemetry.trace import Link, SpanContext, TraceFlags

_NAMESPACE = "loan_application"


def _digest(key) -> bytes:
    return hashlib.sha256(f"{_NAMESPACE}:{key}".encode()).digest()


def application_trace_id(key) -> int:
    """The 128-bit trace id of one application (never zero)."""
    return int.from_bytes(_digest(key)[:16], "big") or 1


def application_context(key) -> Context:
    """A context whose current span is the synthetic root of the application's trace."""
    digest = _digest(key)
    span_context = SpanContext(
        trace_id=application_trace_id(key),
        span_id=int.from_bytes(digest[16:24], "big") or 1,
        is_remote=True,
        trace_flags=TraceFlags(TraceFlags.SAMPLED),
    )
    return trace.set_span_in_context(trace.NonRecordingSpan(span_context))


def join_application_trace(key, carrier: Optional[Mapping[str, str]] = None) -> Tuple[Context, list]:
    """(context, links) for a span that belongs to the application's trace.

    ``carrier`` is the message headers; a valid trace context in it that is not the application's own becomes a link.
    """
    context = application_context(key)
    links = []
    if carrier:
        incoming = trace.get_current_span(extract({k: v for k, v in carrier.items() if k in ("traceparent", "tracestate")})).get_span_context()
        if incoming.is_valid and incoming.trace_id != application_trace_id(key):
            links.append(Link(incoming))
    return context, links
