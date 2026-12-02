"""The decision recorder observes crs_submit_to_decision_seconds once per stored automated decision."""

from decisions.recorder import DecisionRecorder
from decisions.status_log import InMemoryStatusLogWriter
from core.metrics import SUBMIT_TO_DECISION


class _Writer(InMemoryStatusLogWriter):
    def __init__(self, seconds, fail=False):
        super().__init__()
        self._seconds, self._fail = seconds, fail

    def seconds_since_submission(self, sk_id_curr):
        if self._fail:
            raise RuntimeError("db down")
        return self._seconds


def _observations() -> float:
    return SUBMIT_TO_DECISION._sum.get()


def _event(event_id="e1", sk="900000001"):
    return {"event_id": event_id, "sk_id_curr": sk, "status": "approved", "score": 0.02}


def test_a_stored_decision_observes_its_latency():
    before = _observations()
    DecisionRecorder(_Writer(4.0)).handle_decision(_event())
    assert _observations() == before + 4.0


def test_a_replayed_event_is_not_observed_twice():
    recorder = DecisionRecorder(_Writer(3.0))
    recorder.handle_decision(_event())
    before = _observations()
    recorder.handle_decision(_event())  # same event id: duplicate
    assert _observations() == before


def test_fallback_decisions_are_observed_too():
    before = _observations()
    DecisionRecorder(_Writer(20.0)).handle_timeout({"sk_id_curr": "900000002", "missing_groups": ["bureau"]})
    assert _observations() == before + 20.0


def test_a_failing_metric_never_blocks_the_decision():
    writer = _Writer(0, fail=True)
    result = DecisionRecorder(writer).handle_decision(_event("e9", "900000009"))
    assert result.value == "INSERTED"
    assert len(writer.rows) == 1


def test_unknown_submission_time_is_skipped():
    before = _observations()
    DecisionRecorder(_Writer(None)).handle_decision(_event("e5", "900000005"))
    assert _observations() == before
