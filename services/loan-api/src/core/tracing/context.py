"""
Trace context utilities for distributed tracing across services.
"""

from typing import Dict, List, Optional, Tuple
from opentelemetry.context import Context
from opentelemetry.propagate import inject
from opentelemetry.trace import Link

from observability.tracing import application_context, join_application_trace


def create_deterministic_trace_context(sk_id_curr: str) -> Context:
    """
    Create a deterministic trace context based on SK_ID_CURR.

    All services processing the same loan application use the same trace ID, even though Debezium CDC and Flink
    carry no trace headers. The derivation is shared with scoring and the decision recorder: libs/observability/tracing.py.
    """
    return application_context(sk_id_curr)


def join_consumer_trace(
    kafka_headers: Optional[Dict[str, str]],
    sk_id_curr: str,
) -> Tuple[Context, List[Link]]:
    """
    Join the deterministic application trace for ``sk_id_curr`` while preserving any foreign
    incoming ``traceparent`` header (e.g. from Debezium/Kafka) as a span link rather than
    letting it override the application trace ID.
    """
    return join_application_trace(sk_id_curr, kafka_headers)


def extract_or_create_trace_context(
    kafka_headers: Optional[Dict[str, str]],
    sk_id_curr: str,
) -> Context:
    """Return the deterministic application trace context (kept for backwards-compatible callers)."""
    return join_application_trace(sk_id_curr, kafka_headers)[0]


def inject_trace_context() -> Dict[str, str]:
    """Inject current trace context into dict for Kafka headers."""
    headers: Dict[str, str] = {}
    inject(headers)
    return headers
