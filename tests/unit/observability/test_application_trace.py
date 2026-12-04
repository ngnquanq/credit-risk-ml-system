"""One trace per application: intake, consumers and the decision recorder join the same trace (libs/observability/tracing.py)."""

import asyncio
import json

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_ON, TraceIdRatioBased

from core.tracing import extract_or_create_trace_context
from entrypoints import decision_recorder as recorder_entry
from observability.tracing import application_context, application_trace_id, join_application_trace
from workflows import submit_loan
from workflows.dtos import SubmitLoanInput


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setenv("OTEL_SDK_DISABLED", "false")  # the suite sets it to true; a provider made now records
    exporter = InMemorySpanExporter()
    tp = TracerProvider(sampler=ALWAYS_ON)
    tp.add_span_processor(SimpleSpanProcessor(exporter))
    tp.exporter = exporter
    return tp


class Msg:
    def __init__(self, value, headers=None, topic="hc.scoring"):
        self._v, self._h, self._t = value, headers or [], topic

    def value(self): return self._v if isinstance(self._v, bytes) else json.dumps(self._v).encode()
    def headers(self): return self._h
    def topic(self): return self._t


class Repo:
    async def save(self, application):
        self.saved = application


def _submit(payload, sk_id_curr):
    data = SubmitLoanInput(**{**payload, "sk_id_curr": sk_id_curr})
    return asyncio.run(submit_loan.SubmitLoanWorkflow(Repo()).execute(data, {"channel": "self"}))


def test_trace_id_is_stable_distinct_and_matches_the_consumers_context():
    assert application_trace_id("100002") == application_trace_id(100002)
    assert application_trace_id("100002") != application_trace_id("100003")
    consumer_ctx = extract_or_create_trace_context(None, "100002")
    assert trace.get_current_span(consumer_ctx).get_span_context().trace_id == application_trace_id("100002")
    assert trace.get_current_span(application_context("1")).get_span_context().is_valid


def test_intake_consumer_and_recorder_spans_share_one_trace(provider, monkeypatch, valid_create_payload):
    monkeypatch.setattr(submit_loan, "tracer", provider.get_tracer("api-service"))
    _submit(valid_create_payload, "100002")

    consumer = provider.get_tracer("external-bureau-service")
    with consumer.start_as_current_span("external_bureau_process", context=extract_or_create_trace_context({}, "100002")):
        pass

    recorder = provider.get_tracer("decision-recorder")
    msg = Msg({"sk_id_curr": "100002", "status": "approved", "event_id": "e1"})
    context, links = recorder_entry.recorder_trace_context(msg)
    with recorder.start_as_current_span("decision-recorder.process", context=context, links=links):
        pass

    spans = {s.name: s for s in provider.exporter.get_finished_spans()}
    assert set(spans) == {"application.submit", "external_bureau_process", "decision-recorder.process"}
    assert {s.context.trace_id for s in spans.values()} == {application_trace_id("100002")}
    assert spans["application.submit"].attributes["application.channel"] == "self"


def test_recorder_keeps_a_foreign_traceparent_as_a_link_not_a_new_trace(provider):
    other = "00-" + "ab" * 16 + "-" + "cd" * 8 + "-01"
    msg = Msg({"sk_id_curr": 7}, headers=[("traceparent", other.encode())])
    context, links = recorder_entry.recorder_trace_context(msg)
    with provider.get_tracer("decision-recorder").start_as_current_span("p", context=context, links=links):
        pass
    span = provider.exporter.get_finished_spans()[0]
    assert span.context.trace_id == application_trace_id("7")
    assert [format(link.context.trace_id, "032x") for link in span.links] == ["ab" * 16]


def test_own_traceparent_is_not_linked_to_itself():
    own = application_context("7")
    sc = trace.get_current_span(own).get_span_context()
    carrier = {"traceparent": f"00-{sc.trace_id:032x}-{sc.span_id:016x}-01"}
    assert join_application_trace("7", carrier)[1] == []


@pytest.mark.parametrize("value", [b"not json", b"[1, 2]", b'{"status": "approved"}', b"null"])
def test_recorder_without_a_key_follows_the_headers(value):
    msg = Msg(value, headers=[("traceparent", ("00-" + "ab" * 16 + "-" + "cd" * 8 + "-01").encode())])
    context, links = recorder_entry.recorder_trace_context(msg)
    assert links == []
    assert trace.get_current_span(context).get_span_context().trace_id == int("ab" * 16, 16)


def test_one_sampling_ratio_keeps_or_drops_the_whole_application():
    sampler = TraceIdRatioBased(0.1)
    # the decision depends only on the trace id, so every service with the same ratio agrees for one application
    for key in ("1", "2", "3", "100002", "100003"):
        trace_id = application_trace_id(key)
        first = sampler.should_sample(None, trace_id, "a").decision
        assert first == TraceIdRatioBased(0.1).should_sample(None, trace_id, "b").decision


def test_setup_tracing_reads_the_shared_sampling_ratio(monkeypatch):
    from core.tracing import setup as setup_module

    seen = {}
    monkeypatch.setattr(setup_module, "TracerProvider", lambda **kw: seen.update(kw) or TracerProvider(**kw))
    monkeypatch.setattr(setup_module.trace, "set_tracer_provider", lambda p: None)
    monkeypatch.setattr(setup_module, "OTLPSpanExporter", lambda **kw: InMemorySpanExporter())
    monkeypatch.setenv("OTEL_TRACES_SAMPLER_ARG", "0.5")
    setup_module.setup_tracing("x", sampling_rate=0.1)
    assert seen["sampler"].rate == 0.5


def test_full_five_hop_application_trace_ignores_foreign_headers_and_links_them(provider, monkeypatch, valid_create_payload):
    from core.tracing import join_consumer_trace

    monkeypatch.setattr(submit_loan, "tracer", provider.get_tracer("api-service"))
    http_tracer = provider.get_tracer("fastapi-http")
    # 1. Intake under an active FastAPI HTTP request span (random trace_id)
    with http_tracer.start_as_current_span("POST /api/v1/applications") as http_span:
        http_trace_id = http_span.get_span_context().trace_id
        _submit(valid_create_payload, "100099")

    # 2. Bureau consumer receiving a foreign Debezium/Kafka traceparent
    foreign_cdc = "00-" + "11" * 16 + "-" + "22" * 8 + "-01"
    c_ctx, c_links = join_consumer_trace({"traceparent": foreign_cdc}, "100099")
    with provider.get_tracer("external-bureau-service").start_as_current_span(
        "external_bureau_process", context=c_ctx, links=c_links
    ):
        pass

    # 3. Feast readiness coordinator span
    with provider.get_tracer("feast-materializer").start_as_current_span(
        "feast.feature_ready", context=application_context("100099")
    ):
        pass

    # 4. Scoring service span with Knative broker traceparent
    knative_tp = "00-" + "33" * 16 + "-" + "44" * 8 + "-01"
    s_ctx, s_links = join_application_trace("100099", {"traceparent": knative_tp})
    with provider.get_tracer("scoring").start_as_current_span("scoring.inference", context=s_ctx, links=s_links):
        pass

    # 5. Decision recorder span
    msg = Msg({"sk_id_curr": "100099", "status": "approved", "event_id": "e99"})
    r_ctx, r_links = recorder_entry.recorder_trace_context(msg)
    with provider.get_tracer("decision-recorder").start_as_current_span(
        "decision-recorder.process", context=r_ctx, links=r_links
    ):
        pass

    spans = {s.name: s for s in provider.exporter.get_finished_spans()}
    app_spans = [
        spans[name]
        for name in (
            "application.submit",
            "external_bureau_process",
            "feast.feature_ready",
            "scoring.inference",
            "decision-recorder.process",
        )
    ]
    expected_tid = application_trace_id("100099")
    assert {s.context.trace_id for s in app_spans} == {expected_tid}
    assert spans["application.submit"].links[0].context.trace_id == http_trace_id
    assert format(spans["external_bureau_process"].links[0].context.trace_id, "032x") == "11" * 16
    assert format(spans["scoring.inference"].links[0].context.trace_id, "032x") == "33" * 16


def test_setup_tracing_skips_otlp_exporter_when_sdk_disabled(monkeypatch):
    from core.tracing import setup as setup_module

    called = []
    monkeypatch.setattr(setup_module.trace, "set_tracer_provider", lambda p: None)
    monkeypatch.setattr(setup_module, "OTLPSpanExporter", lambda **kw: called.append(kw))
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    setup_module.setup_tracing("api-service")
    assert called == []
