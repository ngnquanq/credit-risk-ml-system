"""Scoring joins the application's trace by its key, whatever trace the Knative request carries (ADR-0007, one trace per application)."""

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_ON

from observability.tracing import application_trace_id
from scoring import app as scoring_app


@pytest.fixture
def spans(monkeypatch):
    monkeypatch.setenv("OTEL_SDK_DISABLED", "false")
    exporter = InMemorySpanExporter()
    provider = TracerProvider(sampler=ALWAYS_ON)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(scoring_app, "tracer", provider.get_tracer("scoring"))
    return exporter


def _client(env):
    env.route("7")
    env.triton.set("7", 0.5, [0.4, 0.1, 0.0])
    return env.build()


def test_score_by_id_without_trace_headers_is_in_the_application_trace(env, spans):
    resp = _client(env).post("/v1/score-by-id", json={"sk_id_curr": 100001}, headers={"ce-id": "e1"})
    assert resp.status_code == 200
    (span,) = spans.get_finished_spans()
    assert span.name == "scoring.inference" and span.context.trace_id == application_trace_id("100001")
    assert span.links == ()


def test_score_by_id_with_another_trace_stays_in_the_application_trace_and_links_it(env, spans):
    other = "00-" + "ab" * 16 + "-" + "cd" * 8 + "-01"
    resp = _client(env).post("/v1/score-by-id", json={"sk_id_curr": 100001}, headers={"ce-id": "e2", "traceparent": other})
    assert resp.status_code == 200
    (span,) = spans.get_finished_spans()
    assert span.context.trace_id == application_trace_id("100001")
    assert [format(link.context.trace_id, "032x") for link in span.links] == ["ab" * 16]
