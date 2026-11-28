#!/usr/bin/env python3
"""Inspect or replay DLQ records without putting secrets on the command line.

``--dlq enrichment`` (default) re-drives ``hc.enrichment.dlq`` to the CDC topic. ``--dlq decisions`` re-drives
``hc.decisions.dlq`` to the ``source_topic`` in each record's headers, which must be one of the decision-path topics in
``contracts/topics/topics.env`` (scoring, scoring dead letter, feature timeout). Dry run unless ``--apply``.
"""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import uuid

from confluent_kafka import Consumer, KafkaError, Producer, TopicPartition


TRACE_HEADERS = frozenset({"traceparent", "tracestate", "baggage"})
REPO_ROOT = Path(__file__).resolve().parents[2]
TOPICS_ENV = REPO_ROOT / "contracts" / "topics" / "topics.env"


def contract_topic(variable: str) -> str:
    prefix = f"{variable}="
    for raw_line in TOPICS_ENV.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line.startswith(prefix):
            return line.split("=", 1)[1].strip()
    raise RuntimeError(f"{variable} is absent from {TOPICS_ENV}")


def topic_from_environment() -> str:
    configured = os.getenv("TOPIC_ENRICHMENT_DLQ")
    if configured:
        return configured
    return contract_topic("TOPIC_ENRICHMENT_DLQ")


def source_topic_from_environment() -> str:
    return os.getenv("CDC_SOURCE_TOPIC") or contract_topic("TOPIC_APPLICATION_CHANGES")


DECISION_SOURCE_VARIABLES = ("TOPIC_SCORING", "TOPIC_SCORING_DLQ", "TOPIC_FEATURE_TIMEOUT")


def dlq_target(kind: str) -> tuple[str, frozenset[str]]:
    """(DLQ topic to read, source topics a record may be replayed to). Names come from topics.env."""
    if kind == "decisions":
        topic = os.getenv("TOPIC_DECISIONS_DLQ") or contract_topic("TOPIC_DECISIONS_DLQ")
        return topic, frozenset(contract_topic(variable) for variable in DECISION_SOURCE_VARIABLES)
    return topic_from_environment(), frozenset({source_topic_from_environment()})


def parse_timestamp(value: str) -> int:
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


def headers_dict(message) -> dict[str, bytes]:
    return {key: value for key, value in (message.headers() or [])}


def record_sk_id(message) -> str | None:
    key = message.key()
    if key:
        try:
            decoded_key = key.decode("utf-8")
        except UnicodeDecodeError:
            decoded_key = None
        if decoded_key is not None:
            try:
                key_object = json.loads(decoded_key)
            except json.JSONDecodeError:
                return decoded_key
            if isinstance(key_object, dict):
                key_payload = key_object.get("payload", key_object)
                if isinstance(key_payload, dict) and key_payload.get("sk_id_curr") is not None:
                    return str(key_payload["sk_id_curr"])
            elif key_object is not None:
                return str(key_object)
    try:
        decoded = json.loads(message.value().decode("utf-8"))
    except (AttributeError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(decoded, dict):
        return None
    payload = decoded.get("payload", decoded)
    if not isinstance(payload, dict):
        return None
    row = payload.get("after", payload if "op" not in payload else None)
    if not isinstance(row, dict) or row.get("sk_id_curr") is None:
        return None
    return str(row["sk_id_curr"])


def matches_filters(message, error_class: str | None, sk_id: str | None) -> bool:
    headers = headers_dict(message)
    if error_class is not None:
        actual = headers.get("error_class", b"").decode("utf-8", errors="replace")
        if actual != error_class:
            return False
    return sk_id is None or record_sk_id(message) == sk_id


def trace_headers(message):
    return [
        (key, value)
        for key, value in (message.headers() or [])
        if key.lower() in TRACE_HEADERS
    ]


def message_in_time_range(message, start_ms: int | None, end_ms: int | None) -> bool:
    if start_ms is None and end_ms is None:
        return True
    _timestamp_type, timestamp_ms = message.timestamp()
    if timestamp_ms is None:
        return False
    return (start_ms is None or timestamp_ms >= start_ms) and (end_ms is None or timestamp_ms < end_ms)


def partition_ranges(consumer: Consumer, topic: str):
    metadata = consumer.list_topics(topic, timeout=10)
    topic_metadata = metadata.topics.get(topic)
    if topic_metadata is None or topic_metadata.error is not None:
        raise RuntimeError(f"Cannot read metadata for DLQ topic {topic}")

    ranges = []
    for partition in sorted(topic_metadata.partitions):
        low, high = consumer.get_watermark_offsets(TopicPartition(topic, partition), timeout=10)
        ranges.append((partition, low, high))
    return ranges


def replay(args) -> dict[str, object]:
    topic, allowed_source_topics = dlq_target(getattr(args, "dlq", "enrichment"))
    bootstrap_servers = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")
    consumer = Consumer(
        {
            "bootstrap.servers": bootstrap_servers,
            "group.id": f"dlq-replay-{uuid.uuid4()}",
            "enable.auto.commit": False,
            "enable.partition.eof": True,
            "auto.offset.reset": "earliest",
        }
    )
    producer = Producer({"bootstrap.servers": bootstrap_servers, "acks": "all"}) if args.apply else None
    delivery_errors = []
    counts = Counter()
    by_error_class = Counter()

    def delivery_callback(error, _message):
        if error is not None:
            delivery_errors.append(str(error))

    try:
        ranges = partition_ranges(consumer, topic)
        assignments = [TopicPartition(topic, partition, start) for partition, start, end in ranges if start < end]
        end_offsets = {partition: end for partition, start, end in ranges if start < end}
        done = {partition for partition, start, end in ranges if start >= end}
        if assignments:
            consumer.assign(assignments)

        while len(done) < len(ranges):
            message = consumer.poll(1.0)
            if message is None:
                continue
            if message.error():
                if message.error().code() == KafkaError._PARTITION_EOF:
                    done.add(message.partition())
                    continue
                raise RuntimeError(f"DLQ consumer error: {message.error()}")

            partition = message.partition()
            end_offset = end_offsets[partition]
            if message.offset() >= end_offset:
                consumer.pause([TopicPartition(topic, partition)])
                done.add(partition)
                continue

            counts["scanned"] += 1
            header_map = headers_dict(message)
            actual_error_class = header_map.get("error_class", b"").decode("utf-8", errors="replace")
            by_error_class[actual_error_class or "missing"] += 1

            if not message_in_time_range(message, args.start, args.end):
                counts["outside_time_range"] += 1
            elif matches_filters(message, args.error_class, args.sk_id):
                counts["matched"] += 1
                source_topic = header_map.get("source_topic", b"").decode("utf-8", errors="replace")
                try:
                    source_partition = int(header_map.get("source_partition", b""))
                except (TypeError, ValueError):
                    source_partition = -1
                if source_topic not in allowed_source_topics or source_partition < 0:
                    counts["invalid_destination"] += 1
                elif producer is not None:
                    producer.produce(
                        topic=source_topic,
                        partition=source_partition,
                        key=message.key(),
                        value=message.value(),
                        headers=trace_headers(message),
                        callback=delivery_callback,
                    )
                    producer.poll(0)
                    counts["replay_queued"] += 1

            if message.offset() + 1 >= end_offset:
                consumer.pause([TopicPartition(topic, partition)])
                done.add(partition)

        if producer is not None:
            remaining = producer.flush()
            if remaining or delivery_errors:
                raise RuntimeError(
                    f"Replay delivery failed: unacknowledged={remaining}, delivery_failures={len(delivery_errors)}"
                )
            counts["replayed"] = counts["replay_queued"]
    finally:
        consumer.close()

    return {
        "mode": "apply" if args.apply else "dry-run",
        "topic": topic,
        "scanned": counts["scanned"],
        "matched": counts["matched"],
        "replayed": counts["replayed"],
        "outside_time_range": counts["outside_time_range"],
        "invalid_destination": counts["invalid_destination"],
        "by_error_class": dict(sorted(by_error_class.items())),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dlq", choices=("enrichment", "decisions"), default="enrichment",
                        help="Which DLQ to read: enrichment (default) or decisions")
    parser.add_argument("--start", type=parse_timestamp, help="Inclusive ISO-8601 start time")
    parser.add_argument("--end", type=parse_timestamp, help="Exclusive ISO-8601 end time")
    parser.add_argument("--error-class", help="Replay only this error_class header")
    parser.add_argument("--sk-id", help="Replay only this application sk_id_curr")
    parser.add_argument("--apply", action="store_true", help="Republish matched records; default is count-only")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.start is not None and args.end is not None and args.start >= args.end:
        raise SystemExit("--start must be earlier than --end")
    print(json.dumps(replay(args), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
