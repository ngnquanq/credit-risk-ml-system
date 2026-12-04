"""
Simple OpenTelemetry setup
"""

import os
from loguru import logger
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import TraceIdRatioBased
from opentelemetry.sdk.resources import Resource
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter


def setup_tracing(service_name: str, sampling_rate: float = 0.1):
    """
    Initialize tracing for a service

    Args:
        service_name: Name of this service (e.g., "api-service")
        sampling_rate: Fraction to sample (0.1 = 10%)

    Returns:
        Tracer instance
    """
    # One trace per application means one sampling ratio for every service (the sampler decides from the trace id):
    # OTEL_TRACES_SAMPLER_ARG sets it for all of them; the argument is the fallback.
    sampling_rate = float(os.getenv("OTEL_TRACES_SAMPLER_ARG", sampling_rate))
    # Use standard OpenTelemetry environment overrides, with the local endpoint as a dev fallback.
    endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "localhost:30317")
    service_name = os.getenv("OTEL_SERVICE_NAME", service_name)

    # Create resource with service name
    resource = Resource(attributes={
        "service.name": service_name
    })

    # Setup provider with resource and sampling
    provider = TracerProvider(
        resource=resource,
        sampler=TraceIdRatioBased(sampling_rate)
    )

    # Setup exporter unless disabled (e.g., unit/integration tests with OTEL_SDK_DISABLED=true)
    if os.getenv("OTEL_SDK_DISABLED", "false").lower() != "true":
        exporter = OTLPSpanExporter(endpoint=endpoint, insecure=True)
        provider.add_span_processor(BatchSpanProcessor(exporter))

    # Set as global
    trace.set_tracer_provider(provider)

    logger.info("Tracing enabled", event="tracing.enabled", traced_service=service_name,
                endpoint=endpoint, sampling_percent=sampling_rate * 100)

    return trace.get_tracer(service_name)
