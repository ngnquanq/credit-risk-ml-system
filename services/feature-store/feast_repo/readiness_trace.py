"""Feast stream processor on the application's trace (one trace per application, libs/observability/tracing.py).

feature_ready and feature_timeout are published with no HTTP request behind them, so the spans join the trace derived from
the application key (sk_id_curr) like the consumers, scoring and the decision recorder do. The span covers the publish call;
the broker acknowledgement arrives later on the producer's thread and is not part of it.
"""

import os
from contextlib import contextmanager

from opentelemetry import trace

try:
    from .application_trace import application_context
except ImportError:
    from application_trace import application_context

_TRACER_NAME = "feast-stream"


def configure_tracing(service_name: str = "feast-stream") -> bool:
    """OTLP export when OTEL_EXPORTER_OTLP_ENDPOINT is set and the SDK is installed; otherwise spans stay no-ops. Returns whether it exports."""
    if os.getenv("OTEL_SDK_DISABLED", "false").lower() == "true" or not os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return False
    try:
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.sdk.trace.sampling import TraceIdRatioBased
    except ImportError:
        return False
    if isinstance(trace.get_tracer_provider(), TracerProvider):
        return True
    provider = TracerProvider(
        resource=Resource.create({"service.name": os.getenv("OTEL_SERVICE_NAME", service_name)}),
        sampler=TraceIdRatioBased(float(os.getenv("OTEL_TRACES_SAMPLER_ARG", "0.1"))),
    )
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"], insecure=True)))
    trace.set_tracer_provider(provider)
    return True


@contextmanager
def application_span(name: str, sk_id_curr, topic: str, tracer=None):
    """A producer span in the application's trace. Attributes carry the topic and the internal key only."""
    tracer = tracer or trace.get_tracer(_TRACER_NAME)
    with tracer.start_as_current_span(
        name, context=application_context(sk_id_curr), kind=trace.SpanKind.PRODUCER,
        attributes={"messaging.destination.name": topic, "application.id": str(sk_id_curr)},
    ) as span:
        yield span
