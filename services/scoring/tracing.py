"""OpenTelemetry setup for the scoring process."""

from __future__ import annotations

import os

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import TraceIdRatioBased


def configure_tracing(service_name: str = "scoring") -> None:
    """Configure OTLP export once per scoring process; honor test/opt-out settings."""
    if os.getenv("OTEL_SDK_DISABLED", "false").lower() == "true":
        return

    # The API only accepts the first global provider. Reuse it if app startup is repeated in-process.
    if isinstance(trace.get_tracer_provider(), TracerProvider):
        return

    sampling_rate = float(os.getenv("OTEL_TRACES_SAMPLER_ARG", "0.1"))
    provider = TracerProvider(
        resource=Resource.create({"service.name": os.getenv("OTEL_SERVICE_NAME", service_name)}),
        sampler=TraceIdRatioBased(sampling_rate),
    )
    exporter = OTLPSpanExporter(
        endpoint=os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4317"),
        insecure=True,
    )
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
