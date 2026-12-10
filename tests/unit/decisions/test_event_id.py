"""Decision recorder event ids: stable per Kafka record, distinct across recreated topics and sources."""

import json
import pytest

from decisions.recorder import DecisionRecorder
from decisions.status_log import InMemoryStatusLogWriter
from entrypoints import decision_recorder as entry


class Msg:
    def __init__(self, topic, value, headers=None, partition=0, offset=5):
        self._t, self._v, self._h, self._p, self._o = topic, value, headers or [], partition, offset

    def topic(self): return self._t
    def value(self): return json.dumps(self._v).encode()
    def headers(self): return self._h
    def partition(self): return self._p
    def offset(self): return self._o


def _decision(event_id="partition:0/offset:5"):
    return {"event_id": event_id, "sk_id_curr": "1", "status": "approved", "band": "LOW"}


def _recorder():
    return DecisionRecorder(InMemoryStatusLogWriter(known_applications={"1", "2"}))


def _ids(recorder):
    return [r.event_id for r in recorder._writer.rows]


def test_same_record_redelivered_is_duplicate():
    rec = _recorder()
    headers = [("ce_source", b"/scoring/a"), ("ce_id", b"partition:0/offset:5")]
    assert entry.dispatch(rec, Msg(entry.SCORING_TOPIC, _decision(), headers)) == "INSERTED"
    assert entry.dispatch(rec, Msg(entry.SCORING_TOPIC, _decision(), headers)) == "DUPLICATE"


def test_same_partition_and_offset_from_another_source_is_new():
    rec = _recorder()
    ce_id = ("ce_id", b"partition:0/offset:5")
    a = Msg(entry.SCORING_TOPIC, {**_decision(), "sk_id_curr": "1"}, [("ce_source", b"/scoring/a"), ce_id])
    b = Msg(entry.SCORING_TOPIC, {**_decision(), "sk_id_curr": "2"}, [("ce_source", b"/scoring/b"), ce_id])
    assert entry.dispatch(rec, a) == "INSERTED"
    assert entry.dispatch(rec, b) == "INSERTED"
    assert len(set(_ids(rec))) == 2


def test_topic_is_the_source_when_the_header_is_absent():
    a = entry.record_event_id(Msg("hc.scoring", {}, [("ce-id", b"partition:0/offset:5")]), "x")
    b = entry.record_event_id(Msg("hc.scoring.dlq", {}, [("ce-id", b"partition:0/offset:5")]), "x")
    assert a != b


def test_dead_letter_ids_follow_the_same_rule():
    rec = _recorder()
    headers = [("ce_source", b"/s"), ("ce_id", b"partition:0/offset:5")]
    assert entry.dispatch(rec, Msg(entry.SCORING_DLQ_TOPIC, {"sk_id_curr": "1"}, headers)) == "INSERTED"
    assert entry.dispatch(rec, Msg(entry.SCORING_DLQ_TOPIC, {"sk_id_curr": "1"}, headers)) == "DUPLICATE"


def test_timeouts_keep_their_own_id():
    rec = _recorder()
    entry.dispatch(rec, Msg(entry.TIMEOUT_TOPIC, {"sk_id_curr": "1", "missing_groups": ["external"]}))
    assert _ids(rec) == ["timeout:1"]


def test_id_fits_the_column():
    assert len(entry.record_event_id(Msg("t", {}, [("ce_id", b"x" * 500)]), "f")) <= 64


def test_fallback_is_stable_per_position():
    a = entry.record_event_id(Msg("t", {}, partition=2, offset=9), "p:2:9")
    assert a == entry.record_event_id(Msg("t", {}, partition=2, offset=9), "p:2:9")
    assert a != entry.record_event_id(Msg("t", {}, partition=2, offset=10), "p:2:10")


class DlqMsg(Msg):
    def key(self):
        return b"key"


class DlqProducer:
    def __init__(self, remaining=0, delivery_error=None):
        self.remaining = remaining
        self.delivery_error = delivery_error

    def produce(self, *args, callback=None, **kwargs):
        self.callback = callback

    def flush(self, timeout):
        if self.delivery_error is not None:
            self.callback(self.delivery_error, None)
        return self.remaining


@pytest.mark.parametrize("producer", [DlqProducer(remaining=1), DlqProducer(delivery_error=RuntimeError("delivery failed"))])
def test_malformed_event_dlq_failure_raises_before_offset_can_be_committed(producer):
    msg = DlqMsg(entry.SCORING_TOPIC, "not-json")
    with pytest.raises(RuntimeError, match="Failed to deliver"):
        entry._send_malformed_to_dlq(producer, msg, ValueError("malformed"))
