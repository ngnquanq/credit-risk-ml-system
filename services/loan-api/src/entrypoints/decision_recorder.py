#!/usr/bin/env python3
"""Decision recorder consumer (E5, E15).

Consumes:
  hc.scoring        decision events from the scoring service
  hc.feature_timeout readiness timeouts (E3)            -> manual_review, features_incomplete
  hc.scoring.dlq    scoring requests that failed retries -> manual_review, scoring_unavailable

Writes one application_status_log row per event (idempotent on event_id), at most one automated
decision per application (unique index, migration 007), and commits
the Kafka offset only after the row is written. Malformed events go to hc.decisions.dlq with the source
headers of the enrichment DLQ (scripts/ops/replay_dlq.py re-drives them to source_topic).
A model score for an application already in manual_review is attached for the reviewer, not applied.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import signal

from confluent_kafka import Consumer, Producer
from prometheus_client import start_http_server
from loguru import logger
from core.log_setup import setup_logging
from core.tracing import setup_tracing
from opentelemetry import trace
from opentelemetry.propagate import extract
from observability.tracing import join_application_trace

from decisions.audit_hook import make_audit_hook
from decisions.dlq import dlq_headers
from decisions.recorder import DecisionRecorder
from decisions.status_log import PostgresStatusLogWriter
from transport_security.kafka_security import kafka_client_config

SCORING_TOPIC = os.getenv("SCORING_TOPIC", "hc.scoring")
TIMEOUT_TOPIC = os.getenv("TIMEOUT_TOPIC", "hc.feature_timeout")
SCORING_DLQ_TOPIC = os.getenv("SCORING_DLQ_TOPIC", "hc.scoring.dlq")
RECORDER_DLQ_TOPIC = os.getenv("RECORDER_DLQ_TOPIC", "hc.decisions.dlq")
GROUP_ID = os.getenv("CONSUMER_GROUP_ID", "decision-recorder")
METRICS_PORT = int(os.getenv("METRICS_PORT", "9102"))  # crs_submit_to_decision_seconds, scraped by a PodMonitor


def _connect():
    import psycopg

    return psycopg.connect(
        host=os.getenv("OPS_DB_HOST", "ops-postgres"),
        port=int(os.getenv("OPS_DB_PORT", "5432")),
        dbname=os.getenv("OPS_DB_NAME", "operations"),
        user=os.environ["OPS_DB_USER"],
        password=os.environ["OPS_DB_PASSWORD"],
    )


def _audit(status_log: PostgresStatusLogWriter):
    """Audit hook when APP_AUDIT_DATABASE_URL is set (Secret audit-secrets); otherwise None and decisions are only logged."""
    url = os.getenv("APP_AUDIT_DATABASE_URL")
    if not url:
        logger.warning("APP_AUDIT_DATABASE_URL is not set: automated decisions are logged, not written to the audit log")
        return None
    from sqlalchemy.ext.asyncio import create_async_engine

    from audit.writer import PostgresAuditWriter
    from core.dbtls import connect_args

    engine = create_async_engine(url, pool_size=1, max_overflow=0, pool_pre_ping=True,
                                 connect_args=connect_args(os.getenv("OPS_DB_SSLMODE", "disable"), os.getenv("OPS_DB_SSLROOTCERT")))
    # One loop for the process: the pooled asyncpg connection belongs to the loop that opened it.
    return make_audit_hook(PostgresAuditWriter(engine), status_log.public_id, asyncio.Runner().run)


def _header(msg, name: str) -> str | None:
    for key, value in msg.headers() or []:
        if key == name and value is not None:
            return value.decode() if isinstance(value, bytes) else str(value)
    return None


def _ce_header(msg, name: str) -> str | None:
    return _header(msg, f"ce_{name}") or _header(msg, f"ce-{name}")


def record_event_id(msg, fallback_id: str) -> str:
    """Stable id of one Kafka record: hash of (ce-source or topic) and (ce-id or fallback_id).

    The Knative KafkaSource ce-id is ``partition:N/offset:M``, which repeats when a topic is recreated,
    so it is never used alone. A redelivery of the same record has the same source and id and maps to the
    same value (idempotent); the same partition/offset from another source or topic does not. 'ev:' plus
    40 hex characters fits event_id VARCHAR(64).
    """
    source = _ce_header(msg, "source") or msg.topic()
    base = _ce_header(msg, "id") or fallback_id
    return "ev:" + hashlib.sha256(f"{source}\x00{base}".encode()).hexdigest()[:40]


def application_key(msg) -> str | None:
    """sk_id_curr of the event, or None when the value is not an event that names one (it is then handled as malformed)."""
    try:
        key = json.loads(msg.value()).get("sk_id_curr")
    except (ValueError, AttributeError, TypeError):
        return None
    return None if key is None else str(key)


def recorder_trace_context(msg):
    """(context, links) of the record's span: the application's trace, with a foreign traceparent kept as a link.

    Scoring answers through Knative and Kafka, which do not keep the trace of the feature consumers, so the application key
    is what joins the decision to the intake span (libs/observability/tracing.py). Without a key the headers decide.
    """
    carrier = {
        key: value.decode("ascii", errors="replace") if isinstance(value, bytes) else str(value)
        for key, value in (msg.headers() or [])
        if key in {"traceparent", "tracestate"} and value is not None
    }
    key = application_key(msg)
    if key is None:
        return extract(carrier), []
    return join_application_trace(key, carrier)


def dispatch(recorder: DecisionRecorder, msg) -> str:
    """Route one Kafka message to the recorder; returns the RecordResult name."""
    event = json.loads(msg.value())
    topic = msg.topic()
    if topic == SCORING_TOPIC:
        event["event_id"] = record_event_id(msg, f"{event.get('event_id')}@{msg.partition()}:{msg.offset()}")
        result = recorder.handle_decision(event)
    elif topic == TIMEOUT_TOPIC:
        result = recorder.handle_timeout(event)
    elif topic == SCORING_DLQ_TOPIC:
        # Dead letters carry the original feature_ready payload; derive a stable id from the message.
        event_id = record_event_id(msg, f"dlq:{msg.partition()}:{msg.offset()}")
        event.setdefault("error", _header(msg, "ce_knativeerrordata") or _header(msg, "ce_knativeerrorcode"))
        result = recorder.handle_dead_letter(event, event_id)
    else:  # pragma: no cover - subscription guarantees the topic
        raise ValueError(f"Unexpected topic {topic}")
    return result.value


def _send_malformed_to_dlq(producer, msg, exc) -> None:
    delivery_errors = []

    def on_delivery(err, _message):
        if err is not None:
            delivery_errors.append(err)

    producer.produce(
        RECORDER_DLQ_TOPIC, key=msg.key(), value=msg.value(),
        headers=dlq_headers(msg, exc, GROUP_ID), callback=on_delivery,
    )
    outstanding = producer.flush(5)
    if outstanding > 0 or delivery_errors:
        raise RuntimeError(f"Failed to deliver malformed event to {RECORDER_DLQ_TOPIC}")


def main() -> None:
    setup_logging("decision-recorder")
    tracer = setup_tracing("decision-recorder")
    bootstrap = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")
    security = kafka_client_config()
    consumer = Consumer({
        "bootstrap.servers": bootstrap,
        "group.id": GROUP_ID,
        "auto.offset.reset": "earliest",
        "enable.auto.commit": False,
        **security,
    })
    producer = Producer({"bootstrap.servers": bootstrap, "acks": "all", **security})
    status_log = PostgresStatusLogWriter(_connect)
    recorder = DecisionRecorder(status_log, audit=_audit(status_log))
    start_http_server(METRICS_PORT)
    consumer.subscribe([SCORING_TOPIC, TIMEOUT_TOPIC, SCORING_DLQ_TOPIC])

    running = True

    def _stop(*_):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    logger.info("Decision recorder started")

    try:
        while running:
            msg = consumer.poll(1.0)
            if msg is None:
                continue
            if msg.error():
                logger.error(f"Kafka error: {msg.error()}")
                continue
            parent_context, links = recorder_trace_context(msg)
            with tracer.start_as_current_span(
                "decision-recorder.process", context=parent_context, links=links,
                record_exception=False, set_status_on_exception=False,
            ) as span:
                span.set_attribute("messaging.system", "kafka")
                span.set_attribute("messaging.destination.name", msg.topic())
                span.set_attribute("messaging.kafka.partition", msg.partition())
                span.set_attribute("messaging.kafka.offset", msg.offset())
                try:
                    result = dispatch(recorder, msg)
                    logger.bind(event="decision_recorded").info(
                        {"topic": msg.topic(), "partition": msg.partition(), "offset": msg.offset(), "result": result}
                    )
                except (ValueError, KeyError, json.JSONDecodeError) as exc:
                    # Poison message: park it and move on.
                    span.set_status(trace.Status(trace.StatusCode.ERROR, "malformed event"))
                    _send_malformed_to_dlq(producer, msg, exc)
                    logger.warning(f"Malformed event sent to {RECORDER_DLQ_TOPIC}: {exc}")
                # Database and audit errors propagate: the offset is not committed and the pod restarts.
                consumer.commit(message=msg, asynchronous=False)
    finally:
        consumer.close()


if __name__ == "__main__":
    main()
