"""Decision events from ``hc.scoring`` (shape: docs/03-handoff/E5-decision-delivery.md section 5, ``services/scoring/engine.py``).

The event carries the score, band, versions, reasons and, when a challenger is routed, a ``shadow`` object. It does not
carry raw feature values; those come from an :class:`monitoring.inputs.InputReader`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import os
from typing import Any, Iterable, Iterator, Mapping, Optional, Protocol, TextIO


@dataclass(frozen=True)
class Shadow:
    version: Optional[str]
    probability: Optional[float]
    band: Optional[str]
    error: Optional[str]


@dataclass(frozen=True)
class DecisionEvent:
    event_id: Optional[str]
    sk_id_curr: Optional[str]
    band: Optional[str]
    status: Optional[str]
    probability: Optional[float]
    model_version: Optional[str]
    reasons: "tuple[str, ...]"
    shadow: Optional[Shadow]
    decided_at: Optional[str]
    # File rules (ADR-0024). None when the event predates them: such an event counts as eligible for PSI and CSI.
    bureau_segment: Optional[str] = None
    feature_coverage: Optional[float] = None
    # Decision-time bin of each model input (feature -> bin index), written by scoring from the bundle's feature_bins.
    feature_bin_codes: Optional[Mapping[str, int]] = None


def _probability(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and 0.0 <= number <= 1.0 else None


def _text(value: Any) -> Optional[str]:
    return None if value is None else str(value)


def _segment(value: Any) -> Optional[str]:
    return value if value in ("no_hit", "thin", "thick") else None


def _codes(value: Any) -> Optional[dict]:
    if not isinstance(value, Mapping):
        return None
    return {str(k): int(v) for k, v in value.items() if isinstance(v, int) and not isinstance(v, bool) and v >= 0}


def parse_event(raw: Mapping[str, Any]) -> DecisionEvent:
    """Tolerant parse: ``probability`` falls back to ``score``; a missing or invalid score means no score was produced."""
    shadow_raw = raw.get("shadow")
    shadow = None
    if isinstance(shadow_raw, Mapping):
        shadow = Shadow(
            _text(shadow_raw.get("version")),
            _probability(shadow_raw.get("probability")),
            _text(shadow_raw.get("band")),
            _text(shadow_raw.get("error")),
        )
    probability = _probability(raw.get("probability"))
    if probability is None:
        probability = _probability(raw.get("score"))
    return DecisionEvent(
        event_id=_text(raw.get("event_id")),
        sk_id_curr=_text(raw.get("sk_id_curr")),
        band=_text(raw.get("band")),
        status=_text(raw.get("status")),
        probability=probability,
        model_version=_text(raw.get("model_version")),
        reasons=tuple(str(r) for r in (raw.get("reasons") or ())),
        shadow=shadow,
        decided_at=_text(raw.get("decided_at")),
        bureau_segment=_segment(raw.get("bureau_segment")),
        feature_coverage=_probability(raw.get("feature_coverage")),
        feature_bin_codes=_codes(raw.get("feature_bin_codes")),
    )


def dedupe(events: Iterable[DecisionEvent]) -> "tuple[list[DecisionEvent], int]":
    """Drop repeated ``event_id`` (the topic delivers at least once). Events without an id are kept."""
    seen: "set[str]" = set()
    kept: "list[DecisionEvent]" = []
    dropped = 0
    for event in events:
        if event.event_id is not None:
            if event.event_id in seen:
                dropped += 1
                continue
            seen.add(event.event_id)
        kept.append(event)
    return kept, dropped


class EventSource(Protocol):
    def read(self) -> Iterator[Mapping[str, Any]]: ...


class JsonlEventSource:
    """One JSON object per line from a file or stream. Blank and unparseable lines are skipped and counted."""

    def __init__(self, stream: TextIO):
        self._stream = stream
        self.skipped = 0
        self.line_count = 0

    @classmethod
    def from_path(cls, path: str) -> "JsonlEventSource":
        return cls(open(path, "r", encoding="utf-8"))

    def read(self) -> Iterator[Mapping[str, Any]]:
        for line in self._stream:
            self.line_count += 1
            line = line.strip()
            if not line:
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                self.skipped += 1
                continue
            if isinstance(value, Mapping):
                yield value
            else:
                self.skipped += 1


class KafkaEventSource:
    """Events of ``topic`` with a broker timestamp in ``[since, until)``, read to the end offsets seen at start.

    Uses a throwaway consumer that assigns partitions directly and never commits, so it leaves no consumer group
    behind and cannot disturb the decision recorder. Needs ``confluent-kafka`` (imported lazily).
    """

    def __init__(self, bootstrap_servers: str, topic: str, since: datetime, until: datetime, timeout_s: float = 30.0):
        self._bootstrap, self._topic = bootstrap_servers, topic
        self._since, self._until = since, until
        self._timeout = timeout_s
        self.offsets: dict[str, dict[str, int | None]] = {}

    def read(self) -> Iterator[Mapping[str, Any]]:
        from confluent_kafka import Consumer, TopicPartition
        from transport_security.kafka_security import kafka_client_config

        consumer = Consumer(
            {
                "bootstrap.servers": self._bootstrap,
                "group.id": f"model-monitoring-{os.getpid()}",
                "enable.auto.commit": False,
                "auto.offset.reset": "earliest",
                **kafka_client_config(),
            }
        )
        try:
            metadata = consumer.list_topics(self._topic, timeout=self._timeout)
            partitions = sorted(metadata.topics[self._topic].partitions)
            since_ms = int(self._since.timestamp() * 1000)
            until_ms = int(self._until.timestamp() * 1000)
            starts = consumer.offsets_for_times([TopicPartition(self._topic, p, since_ms) for p in partitions], timeout=self._timeout)
            ends = {p: consumer.get_watermark_offsets(TopicPartition(self._topic, p), timeout=self._timeout)[1] for p in partitions}
            # The end offsets are exclusive. A null start means there was no offset for the start timestamp.
            self.offsets = {
                str(tp.partition): {"start": tp.offset if tp.offset >= 0 else None, "end": ends[tp.partition]}
                for tp in starts
            }
            active = {tp.partition: tp.offset for tp in starts if tp.offset >= 0 and tp.offset < ends[tp.partition]}
            if not active:
                return
            consumer.assign([TopicPartition(self._topic, p, o) for p, o in active.items()])
            while active:
                message = consumer.poll(5.0)
                if message is None:
                    # The end offsets seen at start were not reached: the window is incomplete, so say so instead of
                    # reporting statistics over a partial read.
                    raise TimeoutError(f"timed out before reading partitions {sorted(active)} of {self._topic} to their end offsets")
                if message.error():
                    continue
                partition = message.partition()
                if partition not in active:
                    continue
                offset = message.offset()
                if offset + 1 >= ends[partition]:
                    active.pop(partition, None)
                if offset >= ends[partition] or message.timestamp()[1] >= until_ms:
                    continue
                try:
                    value = json.loads(message.value())
                except (TypeError, ValueError):
                    continue
                if isinstance(value, Mapping):
                    yield value
        finally:
            consumer.close()


def window(hours: float, now: Optional[datetime] = None) -> "tuple[datetime, datetime]":
    end = now or datetime.now(timezone.utc)
    return datetime.fromtimestamp(end.timestamp() - hours * 3600, tz=timezone.utc), end
