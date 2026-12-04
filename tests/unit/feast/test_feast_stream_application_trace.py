"""The Feast stream processor's feature_ready and feature_timeout events join the application's trace."""

import sys
from pathlib import Path

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_ON

from observability.tracing import application_trace_id

ROOT = Path(__file__).resolve().parents[3]
FEAST = ROOT / "services/feature-store/feast_repo"
sys.path.insert(0, str(FEAST))

import readiness_trace  # noqa: E402


@pytest.fixture
def exporter(monkeypatch):
    monkeypatch.setenv("OTEL_SDK_DISABLED", "false")
    exporter = InMemorySpanExporter()
    provider = TracerProvider(sampler=ALWAYS_ON)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return exporter, provider.get_tracer("feast-stream")


def test_the_trace_helper_is_a_copy_of_the_library_module():
    assert (FEAST / "application_trace.py").read_text() == (ROOT / "libs/observability/tracing.py").read_text()
    dockerfile = (FEAST / "Dockerfile").read_text()
    assert "readiness_trace.py" in dockerfile and "application_trace.py" in dockerfile
    requirements = (FEAST / "requirements.txt").read_text()
    assert "opentelemetry-api==" in requirements and "opentelemetry-exporter-otlp-proto-grpc==" in requirements


@pytest.mark.parametrize("topic", ["hc.feature_ready", "hc.feature_timeout"])
def test_publish_span_is_in_the_application_trace(exporter, topic):
    spans, tracer = exporter
    with readiness_trace.application_span(f"feast.publish {topic}", "100001", topic, tracer=tracer):
        pass
    (span,) = spans.get_finished_spans()
    assert span.context.trace_id == application_trace_id("100001")
    assert span.kind == trace.SpanKind.PRODUCER
    assert span.attributes["messaging.destination.name"] == topic and span.attributes["application.id"] == "100001"


def test_two_events_of_one_application_share_a_trace_and_others_do_not(exporter):
    spans, tracer = exporter
    for key in ("100001", "100001", "100002"):
        with readiness_trace.application_span("feast.publish", key, "t", tracer=tracer):
            pass
    ids = [s.context.trace_id for s in spans.get_finished_spans()]
    assert ids[0] == ids[1] != ids[2]


def test_tracing_stays_off_without_an_endpoint(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    assert readiness_trace.configure_tracing() is False
