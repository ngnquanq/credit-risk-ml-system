#!/usr/bin/env python3
"""Look up external bureau data for new applications from Debezium CDC."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
import time
from typing import Any, Dict, Optional

from confluent_kafka import Consumer, Producer, TopicPartition
from loguru import logger
from opentelemetry.propagate import inject

from core.log_setup import setup_logging
from core.tracing import extract_or_create_trace_context, join_consumer_trace, setup_tracing
from infrastructure.external.bureau_client import fetch_bureau_by_loan_id, fetch_external_scores, list_bureau_applicants
from infrastructure.external.bureau_sim import provider_from_env
from infrastructure.external.clickhouse_errors import TRANSIENT_LOOKUP_ERRORS, is_transient_lookup_error  # noqa: F401
from transport_security.kafka_security import kafka_client_config

if __name__ == "__main__":
    setup_logging("bureau-consumer")

tracer = setup_tracing("external-bureau-service", sampling_rate=0.1)

TRACE_HEADERS = frozenset({"traceparent", "tracestate", "baggage"})
NO_HIT, THIN, THICK = "no_hit", "thin", "thick"


def bureau_segment(trades: int, thin_below: int) -> str:
    """no_hit (no trade lines), thin (fewer than ``thin_below``; Siddiqi ch. 6 p. 106) or thick. Counts only, no PII."""
    if trades <= 0:
        return NO_HIT
    return THIN if trades < thin_below else THICK


class TransientLookupFailure(RuntimeError):
    """The warehouse is unavailable. The batch is replayed after a pause, never dead-lettered: an outage is
    not a bad record, and dead-lettering it would send every application to manual review."""


class ExternalBureauService:
    def __init__(self):
        self.bootstrap_servers = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")
        self.source_topic = os.getenv("CDC_SOURCE_TOPIC", "hc.applications.public.loan_applications")
        self.raw_topic = os.getenv("RAW_TOPIC_EXT", "hc.application_ext_raw")
        self.dlq_topic = os.getenv("TOPIC_ENRICHMENT_DLQ", "hc.enrichment.dlq")
        self.group_id = os.getenv("CONSUMER_GROUP_ID", "external-bureau-service")
        self.max_attempts = max(1, int(os.getenv("ENRICHMENT_MAX_ATTEMPTS", "3")))
        self.retry_base_s = max(0.0, float(os.getenv("ENRICHMENT_RETRY_BASE_S", "0.2")))
        self.max_pause_s = max(1.0, float(os.getenv("ENRICHMENT_MAX_PAUSE_S", "30")))
        self.thin_below = max(1, int(os.getenv("BUREAU_THIN_TRADES", "2")))
        # None: the real provider. Otherwise the lab-only simulator (ADR-0024).
        self.simulator = provider_from_env(list_bureau_applicants)

        security = kafka_client_config()
        self.consumer = Consumer(
            {
                "bootstrap.servers": self.bootstrap_servers,
                "group.id": self.group_id,
                "auto.offset.reset": "earliest",
                "enable.auto.commit": False,
                **security,
            }
        )
        self.producer = Producer({"bootstrap.servers": self.bootstrap_servers, "acks": "all", **security})

        logger.info("External Bureau Service initialized")
        logger.info(f"Source topic: {self.source_topic}")
        logger.info(f"Raw topic: {self.raw_topic} (for Flink aggregation)")

    async def fetch_and_prepare_raw_data(self, sk_id_curr: str) -> Dict[str, Any]:
        """Fetch the complete raw schema consumed by the Flink bureau job."""
        sk_id_curr_int = int(sk_id_curr)
        lookup_id = sk_id_curr_int
        if self.simulator is not None:
            # The records are read under the borrowed id but published under the application's own id below.
            borrowed = await asyncio.to_thread(self.simulator.lookup_id, sk_id_curr)
            lookup_id = borrowed if borrowed is not None else sk_id_curr_int
        bureau_data = await fetch_bureau_by_loan_id(lookup_id)
        if lookup_id != sk_id_curr_int:
            # Rows carry the borrowed applicant's id; the published records belong to the new application.
            for table in ("bureau", "bureau_balance"):
                for record in bureau_data.get(table, []):
                    if "sk_id_curr" in record:
                        record["sk_id_curr"] = sk_id_curr_int
        external_scores = await fetch_external_scores(lookup_id)
        if lookup_id != sk_id_curr_int and "sk_id_curr" in external_scores:
            external_scores["sk_id_curr"] = sk_id_curr_int

        for key in ("ext_source_1", "ext_source_2", "ext_source_3"):
            if key in external_scores and external_scores[key] is not None:
                try:
                    external_scores[key] = float(external_scores[key])
                except (TypeError, ValueError):
                    pass

        raw_data = {
            **bureau_data,
            "external_scores": external_scores,
            "sk_id_curr": sk_id_curr,
            "ts": time.time(),
        }
        trades = len(bureau_data.get("bureau", []))
        # Codes and counts only. The Flink job ignores them; scoring derives the same segment from the aggregated
        # BUREAU_TOTAL_COUNT in the online store. They are here for the topic's readers and the logs.
        raw_data["bureau_trades"] = trades
        raw_data["bureau_segment"] = bureau_segment(trades, self.thin_below)
        logger.bind(event="bureau_fetched").info(
            {
                "sk_id_curr": sk_id_curr,
                "bureau_segment": raw_data["bureau_segment"],
                "simulated": lookup_id != sk_id_curr_int,
                "bureau_count": len(bureau_data.get("bureau", [])),
                "balance_count": len(bureau_data.get("bureau_balance", [])),
                "has_ext_scores": bool(external_scores),
            }
        )
        return raw_data

    @staticmethod
    def _debezium_envelope(cdc_message: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(cdc_message, dict):
            return None
        payload = cdc_message.get("payload", cdc_message)
        if not isinstance(payload, dict) or "op" not in payload:
            return None
        return payload

    def _extract_sk_id_curr_from_cdc(self, cdc_message: Dict[str, Any]) -> Optional[str]:
        """Return the key only for Debezium create and snapshot records."""
        envelope = self._debezium_envelope(cdc_message)
        if envelope is None or envelope.get("op") not in {"c", "r"}:
            return None
        after = envelope.get("after")
        if not isinstance(after, dict) or after.get("sk_id_curr") is None:
            return None
        return str(after["sk_id_curr"])

    def _classify_value(self, value: Optional[bytes]):
        if value is None:
            return "skip", None, "tombstone"
        try:
            cdc_message = json.loads(value.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return "dlq", exc, "parse_error"

        envelope = self._debezium_envelope(cdc_message)
        if envelope is None:
            return "skip", None, "non_debezium"
        op = envelope.get("op")
        if isinstance(op, str) and op in {"u", "d"}:
            # These lookups depend only on sk_id_curr. Application field updates are handled by Flink.
            return "skip", None, f"debezium_{op}"
        if not isinstance(op, str) or op not in {"c", "r"}:
            return "skip", None, "non_debezium"

        after = envelope.get("after")
        if not isinstance(after, dict):
            return "dlq", ValueError("Debezium create/snapshot record has no after row"), "invalid_after"
        sk_id_curr = after.get("sk_id_curr")
        try:
            if isinstance(sk_id_curr, bool) or sk_id_curr is None or int(str(sk_id_curr)) <= 0:
                raise ValueError
        except (TypeError, ValueError):
            return "dlq", ValueError("Debezium record has no valid sk_id_curr"), "invalid_sk_id_curr"
        return "process", str(sk_id_curr), "debezium_create_or_snapshot"

    @staticmethod
    def _decoded_headers(message) -> Dict[str, str]:
        headers = {}
        for key, value in message.headers() or []:
            if key.lower() not in TRACE_HEADERS:
                continue
            headers[key] = value.decode("utf-8", errors="replace") if isinstance(value, bytes) else str(value)
        return headers

    @staticmethod
    def _trace_headers(message):
        headers = []
        for key, value in message.headers() or []:
            if key.lower() in TRACE_HEADERS:
                headers.append((key, value.encode("utf-8") if isinstance(value, str) else value))
        return headers

    def _dlq_headers(self, message, error: Exception, attempts: int):
        return self._trace_headers(message) + [
            ("error", str(error)[:1000].encode("utf-8")),
            ("error_class", type(error).__name__.encode("utf-8")),
            ("attempts", str(attempts).encode("ascii")),
            ("source_topic", message.topic().encode("utf-8")),
            ("source_partition", str(message.partition()).encode("ascii")),
            ("source_offset", str(message.offset()).encode("ascii")),
            ("consumer_group", self.group_id.encode("utf-8")),
            ("failed_at", datetime.now(timezone.utc).isoformat().encode("ascii")),
        ]

    async def _process_single(self, sk_id_curr: str, parent_context, links=None):
        async with self._semaphore:
            with tracer.start_as_current_span("external_bureau_process", context=parent_context, links=links or ()) as span:
                span.set_attribute("sk_id_curr", sk_id_curr)
                raw_data = await self.fetch_and_prepare_raw_data(sk_id_curr)
                trace_headers = {}
                inject(trace_headers)
                return raw_data, trace_headers

    async def _lookup_with_retry(self, sk_id_curr: str, parent_context, links=None):
        for attempt in range(1, self.max_attempts + 1):
            try:
                data, headers = await self._process_single(sk_id_curr, parent_context, links)
                return data, headers, None, attempt
            except Exception as exc:
                retry = is_transient_lookup_error(exc) and attempt < self.max_attempts
                if not retry:
                    return None, {}, exc, attempt
                delay = self.retry_base_s * (2 ** (attempt - 1))
                logger.bind(event="enrichment_retry").warning(
                    {"sk_id_curr": sk_id_curr, "attempt": attempt, "delay_s": delay, "error_class": type(exc).__name__}
                )
                await asyncio.sleep(delay)
        raise AssertionError("retry loop exhausted without an outcome")

    def _rewind(self, messages) -> None:
        """Seek every partition in the batch back to its first offset so the batch is consumed again."""
        first = {}
        for message in messages:
            key = (message.topic(), message.partition())
            first[key] = min(first.get(key, message.offset()), message.offset())
        for (topic, partition), offset in first.items():
            self.consumer.seek(TopicPartition(topic, partition, offset))

    def _commit_batch(self) -> bool:
        try:
            offsets = self.consumer.commit(asynchronous=False)
        except Exception as exc:
            logger.bind(event="consumer_commit_failed").error({"error": str(exc)})
            return False
        for offset in offsets or []:
            error = getattr(offset, "error", None)
            error = error() if callable(error) else error
            if error:
                logger.bind(event="consumer_commit_failed").error({"error": str(error)})
                return False
        return True

    async def _process_batch(self, messages) -> bool:
        lookups = []
        dlq_records = []
        for message in messages:
            if message.error():
                logger.bind(event="consumer_error").error({"error": str(message.error())})
                return False

            action, detail, reason = self._classify_value(message.value())
            if action == "skip":
                logger.bind(event="cdc_record_skipped").debug(
                    {"reason": reason, "topic": message.topic(), "partition": message.partition(), "offset": message.offset()}
                )
                continue
            if action == "dlq":
                dlq_records.append((message, detail, 1))
                continue

            sk_id_curr = detail
            parent_context, links = join_consumer_trace(self._decoded_headers(message), sk_id_curr)
            lookups.append((message, sk_id_curr, parent_context, links))

        results = await asyncio.gather(
            *(self._lookup_with_retry(sk_id, context, links) for _, sk_id, context, links in lookups)
        )

        transient = [error for _, _, error, _ in results if is_transient_lookup_error(error)]
        if transient:
            # Produce nothing and commit nothing: run() rewinds to the batch start and retries after a pause.
            raise TransientLookupFailure(f"{len(transient)} lookups failed, first: {type(transient[0]).__name__}")

        outputs = []
        for (message, sk_id_curr, _, _), (data, trace_headers, error, attempts) in zip(lookups, results):
            if error is not None:
                logger.bind(event="bureau_error").error(
                    {"sk_id_curr": sk_id_curr, "error": str(error), "attempts": attempts}
                )
                dlq_records.append((message, error, attempts))
            else:
                outputs.append((sk_id_curr, data, trace_headers))

        delivery_errors = []

        def delivery_callback(error, delivered_message):
            self._delivery_callback(error, delivered_message)
            if error is not None:
                delivery_errors.append(error)

        try:
            for message, error, attempts in dlq_records:
                self.producer.produce(
                    topic=self.dlq_topic,
                    key=message.key(),
                    value=message.value(),
                    headers=self._dlq_headers(message, error, attempts),
                    callback=delivery_callback,
                )
            for sk_id_curr, data, trace_headers in outputs:
                headers = [
                    (key, value.encode("utf-8") if isinstance(value, str) else value)
                    for key, value in trace_headers.items()
                ]
                self.producer.produce(
                    topic=self.raw_topic,
                    key=sk_id_curr.encode("utf-8"),
                    value=json.dumps(data).encode("utf-8"),
                    headers=headers,
                    callback=delivery_callback,
                )
        except Exception as exc:
            logger.bind(event="producer_enqueue_failed").error({"error": str(exc)})
            self.producer.flush()
            return False

        remaining = self.producer.flush()
        if remaining or delivery_errors:
            logger.bind(event="producer_batch_failed").error(
                {"unacknowledged": remaining, "delivery_failures": len(delivery_errors)}
            )
            return False
        return self._commit_batch()

    async def run(self):
        batch_size = int(os.getenv("CONSUMER_BATCH_SIZE", "50"))
        concurrency = int(os.getenv("CH_BUREAU_POOL_SIZE", "20"))
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=concurrency))
        self._semaphore = asyncio.Semaphore(concurrency)
        logger.info(f"Starting External Bureau Service (batch_size={batch_size}, concurrency={concurrency})...")

        try:
            self.consumer.subscribe([self.source_topic])
            pause_s = 1.0
            while True:
                messages = self.consumer.consume(num_messages=batch_size, timeout=0.5)
                if not messages:
                    continue
                try:
                    committed = await self._process_batch(messages)
                except TransientLookupFailure as exc:
                    logger.bind(event="enrichment_paused").warning({"error": str(exc), "pause_s": pause_s})
                    self._rewind(messages)
                    await asyncio.sleep(pause_s)
                    pause_s = min(self.max_pause_s, pause_s * 2)
                    continue
                pause_s = 1.0
                if not committed:
                    raise RuntimeError("Bureau batch was not safely committed")
        except KeyboardInterrupt:
            logger.info("Shutting down External Bureau Service...")
        finally:
            self.consumer.close()
            self.producer.flush()

    @staticmethod
    def _delivery_callback(error, message):
        if error is not None:
            logger.error(f"Message delivery failed: {error}")
        else:
            logger.debug(f"Message delivered to {message.topic()} [{message.partition()}] at offset {message.offset()}")


async def main():
    await ExternalBureauService().run()


if __name__ == "__main__":
    asyncio.run(main())
