"""Decision recorder (E5) and fallback rules (E15)."""

import pytest

from decisions import fallback
from decisions.recorder import DecisionRecorder
from decisions.status_log import InMemoryStatusLogWriter, RecordResult, StatusRow


def _decision(event_id="e1", status="manual_review", **extra):
    return {
        "event_id": event_id,
        "sk_id_curr": "100002",
        "band": "UNDER_REVIEW",
        "status": status,
        "score": 0.31,
        "reasons": ["score_band"],
        "reason_codes": ["EXT_SCORE_LOW"],
        "model_version": "7",
        "feature_set_sha256": "9f2c",
        **extra,
    }


@pytest.fixture
def writer():
    return InMemoryStatusLogWriter(known_applications={"100002"})


def test_decision_is_recorded_once(writer):
    recorder = DecisionRecorder(writer)
    assert recorder.handle_decision(_decision()) is RecordResult.INSERTED
    assert recorder.handle_decision(_decision()) is RecordResult.DUPLICATE
    assert len(writer.rows) == 1
    row = writer.rows[0]
    assert row.status == "manual_review"
    assert row.created_by == "decision-recorder"
    assert row.metadata["reason_codes"] == ["EXT_SCORE_LOW"]
    assert row.metadata["feature_set_sha256"] == "9f2c"


def test_shadow_result_is_retained_as_advisory_evidence(writer):
    shadow = {"version": "8", "probability": 0.42, "band": "UNDER_REVIEW",
              "reason_codes": ["EXT_SCORE_LOW"]}
    DecisionRecorder(writer).handle_decision(_decision(shadow=shadow))
    row = writer.rows[0]
    assert row.metadata["shadow"] == shadow
    assert row.status == "manual_review"  # challenger evidence never changes the disposition


def test_unknown_application_is_reported(writer):
    event = {**_decision(), "sk_id_curr": "999"}
    assert DecisionRecorder(writer).handle_decision(event) is RecordResult.UNKNOWN_APPLICATION
    assert writer.rows == []


def test_decision_with_invalid_status_is_rejected(writer):
    with pytest.raises(ValueError):
        DecisionRecorder(writer).handle_decision(_decision(status="maybe"))


def test_timeout_goes_to_manual_review(writer):
    result = DecisionRecorder(writer).handle_timeout(
        {"event_id": "t1", "sk_id_curr": "100002", "missing_groups": ["dwh", "external", "dwh"]}
    )
    assert result is RecordResult.INSERTED
    row = writer.rows[0]
    assert row.status == "manual_review"
    assert row.metadata == {"reasons": ["features_incomplete"], "missing_groups": ["dwh", "external"]}


def test_timeout_from_the_coordinator_has_no_event_id(writer):
    payload = {"sk_id_curr": "100002", "missing_groups": ["external"], "first_seen_ts": 1795844962.8}
    assert DecisionRecorder(writer).handle_timeout(payload) is RecordResult.INSERTED
    row = writer.rows[0]
    assert (row.event_id, row.status) == ("timeout:100002", "manual_review")


def test_dead_letter_goes_to_manual_review(writer):
    DecisionRecorder(writer).handle_dead_letter({"sk_id_curr": "100002", "error": "502"}, "dlq:0:42")
    row = writer.rows[0]
    assert (row.event_id, row.status) == ("dlq:0:42", "manual_review")
    assert row.metadata["reasons"] == ["scoring_unavailable"]


@pytest.mark.parametrize(
    "decision",
    [fallback.for_timeout([]), fallback.for_timeout(["application"]), fallback.for_dead_letter(None),
     fallback.for_dead_letter("x" * 10_000)],
)
def test_fallback_never_approves(decision):
    assert decision.status == "manual_review"


def test_audit_hook_sees_every_decision(writer):
    seen = []
    recorder = DecisionRecorder(writer, audit=lambda action, sk, details: seen.append((action, sk, details["status"])))
    recorder.handle_decision(_decision())
    recorder.handle_timeout({"event_id": "t1", "sk_id_curr": "100002"})
    assert seen == [("decision", "100002", "manual_review"), ("decision_fallback", "100002", "manual_review")]


def test_status_row_rejects_non_decision_statuses():
    with pytest.raises(ValueError):
        StatusRow(event_id="e", sk_id_curr="1", status="submitted", created_by="x")
    with pytest.raises(ValueError):
        StatusRow(event_id="", sk_id_curr="1", status="approved", created_by="x")


def test_one_automated_decision_per_application(writer):
    recorder = DecisionRecorder(writer)
    assert recorder.handle_decision(_decision("e1", status="approved")) is RecordResult.INSERTED
    # a re-score, a timeout and a scoring dead letter for the same application are all dropped
    assert recorder.handle_decision(_decision("e2", status="rejected")) is RecordResult.ALREADY_DECIDED
    assert recorder.handle_timeout({"event_id": "t1", "sk_id_curr": "100002", "missing_groups": ["dwh"]}) is RecordResult.ALREADY_DECIDED
    assert recorder.handle_dead_letter({"sk_id_curr": "100002", "error": "x"}, "dlq:0:1") is RecordResult.ALREADY_DECIDED
    assert [r.status for r in writer.rows] == ["approved"]
    assert recorder.already_decided_count == 3
    # the same event replayed is still reported as a duplicate
    assert recorder.handle_decision(_decision("e1", status="approved")) is RecordResult.DUPLICATE


def test_timeout_after_nothing_decided_records_manual_review(writer):
    recorder = DecisionRecorder(writer)
    event = {"event_id": "t1", "sk_id_curr": "100002", "missing_groups": ["dwh"]}
    assert recorder.handle_timeout(event) is RecordResult.INSERTED
    assert writer.rows[0].status == "manual_review"
    assert writer.rows[0].automated_decision is True
    # a later score does not override manual review; it is attached (see the late-score tests below)
    assert recorder.handle_decision(_decision("e9", status="approved")) is RecordResult.SCORE_ATTACHED


def test_different_applications_are_decided_independently(writer):
    writer.known_applications.add("100003")
    recorder = DecisionRecorder(writer)
    assert recorder.handle_decision(_decision("e1")) is RecordResult.INSERTED
    assert recorder.handle_decision({**_decision("e2"), "sk_id_curr": "100003"}) is RecordResult.INSERTED


class _Cursor:
    """Records SQL; models the two unique indexes the way PostgreSQL reports them."""

    def __init__(self, log, event_seen, decided):
        self.log, self.event_seen, self.decided = log, event_seen, decided
        self.rowcount = 0
        self._row = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.log.append((sql, params))
        if sql.startswith("INSERT"):
            self.rowcount = 0 if (self.event_seen or self.decided) else 1
        else:
            self._row = (1,) if self.event_seen else None

    def fetchone(self):
        return self._row


class _Conn:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self):
        return self._cursor

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


@pytest.mark.parametrize("event_seen,decided,expected", [
    (False, False, RecordResult.INSERTED),
    (True, True, RecordResult.DUPLICATE),
    (False, True, RecordResult.ALREADY_DECIDED),
])
def test_postgres_writer_tells_replay_from_second_decision(event_seen, decided, expected):
    from decisions.status_log import PostgresStatusLogWriter

    log = []
    writer = PostgresStatusLogWriter(lambda: _Conn(_Cursor(log, event_seen, decided)))
    assert writer.insert_once(StatusRow("e1", "100002", "approved", "decision-recorder")) is expected
    insert_sql, params = log[0]
    assert "ON CONFLICT DO NOTHING" in insert_sql and "automated_decision" in insert_sql
    assert params[-1] is True


# E5: a manual review decision is never overridden by a later model score; the score is kept for the reviewer.

def test_late_score_after_timeout_is_attached_not_decided(writer):
    recorder = DecisionRecorder(writer)
    assert recorder.handle_timeout({"event_id": "t1", "sk_id_curr": "100002", "missing_groups": ["dwh"]}) is RecordResult.INSERTED
    assert recorder.handle_decision(_decision("e1", status="approved", score=0.05)) is RecordResult.SCORE_ATTACHED
    automated = [r for r in writer.rows if r.automated_decision]
    assert [r.status for r in automated] == ["manual_review"]
    assert not any(r.status in {"approved", "rejected"} for r in writer.rows)
    attached = writer.rows[-1]
    assert (attached.status, attached.automated_decision) == ("manual_review", False)
    assert attached.metadata["score"] == 0.05
    assert attached.metadata["late_score"]["status"] == "approved"
    assert attached.metadata["reasons"] == ["score_attached"]
    assert recorder.already_decided_count == 0


def test_replayed_score_after_scoring_dead_letter_is_attached(writer):
    recorder = DecisionRecorder(writer)
    recorder.handle_dead_letter({"sk_id_curr": "100002", "error": "502"}, "dlq:0:1")
    assert recorder.handle_decision(_decision("e2", status="rejected")) is RecordResult.SCORE_ATTACHED
    assert [r.status for r in writer.rows] == ["manual_review", "manual_review"]
    assert [r.automated_decision for r in writer.rows] == [True, False]


def test_second_score_after_policy_band_manual_review_is_attached(writer):
    recorder = DecisionRecorder(writer)
    assert recorder.handle_decision(_decision("e1")) is RecordResult.INSERTED
    assert recorder.handle_decision(_decision("e2", status="approved")) is RecordResult.SCORE_ATTACHED


def test_attached_score_replay_is_a_duplicate(writer):
    recorder = DecisionRecorder(writer)
    recorder.handle_timeout({"event_id": "t1", "sk_id_curr": "100002"})
    assert recorder.handle_decision(_decision("e1", status="approved")) is RecordResult.SCORE_ATTACHED
    assert recorder.handle_decision(_decision("e1", status="approved")) is RecordResult.DUPLICATE
    assert len(writer.rows) == 2


def test_score_after_approval_is_still_dropped_and_counted(writer):
    recorder = DecisionRecorder(writer)
    recorder.handle_decision(_decision("e1", status="approved"))
    assert recorder.handle_decision(_decision("e2", status="rejected")) is RecordResult.ALREADY_DECIDED
    assert len(writer.rows) == 1 and recorder.already_decided_count == 1


def test_fallback_after_manual_review_is_not_attached(writer):
    recorder = DecisionRecorder(writer)
    recorder.handle_timeout({"event_id": "t1", "sk_id_curr": "100002"})
    assert recorder.handle_dead_letter({"sk_id_curr": "100002"}, "dlq:0:1") is RecordResult.ALREADY_DECIDED
    assert len(writer.rows) == 1


def test_postgres_writer_reads_the_automated_status():
    from decisions.status_log import PostgresStatusLogWriter

    class Cur(_Cursor):
        def execute(self, sql, params=None):
            self.log.append((sql, params))
            self._row = ("manual_review",)

    log = []
    writer = PostgresStatusLogWriter(lambda: _Conn(Cur(log, False, False)))
    assert writer.automated_status("100002") == "manual_review"
    assert "automated_decision" in log[0][0] and log[0][1] == ("100002",)


def _person_decides(writer, outcome, sk_id_curr="100002"):
    from decisions.status_log import StatusRow

    row = StatusRow(event_id=f"review:{outcome}", sk_id_curr=sk_id_curr, status=outcome, created_by="reviewer-sub",
                    metadata={"reviewer": "reviewer-sub", "reason_code": "income_verified"}, automated_decision=False)
    assert writer.insert_once(row) is RecordResult.INSERTED


@pytest.mark.parametrize("outcome", ["approved", "rejected"])
def test_late_score_after_a_person_decided_is_dropped_not_put_back_in_the_queue(writer, outcome):
    recorder = DecisionRecorder(writer)
    recorder.handle_timeout({"event_id": "t1", "sk_id_curr": "100002", "missing_groups": ["dwh"]})
    _person_decides(writer, outcome)
    assert recorder.handle_decision(_decision("e1", status="approved", score=0.05)) is RecordResult.ALREADY_DECIDED
    assert [r.status for r in writer.rows] == ["manual_review", outcome]  # no new manual_review row
    assert writer.latest_disposition("100002") == outcome
    assert recorder.already_decided_count == 1


def test_late_score_is_attached_while_the_application_is_still_in_review_even_after_a_prior_attach(writer):
    recorder = DecisionRecorder(writer)
    recorder.handle_timeout({"event_id": "t1", "sk_id_curr": "100002"})
    assert recorder.handle_decision(_decision("e1", status="approved")) is RecordResult.SCORE_ATTACHED
    assert writer.latest_disposition("100002") == "manual_review"
    _person_decides(writer, "rejected")
    assert recorder.handle_decision(_decision("e2", status="approved")) is RecordResult.ALREADY_DECIDED
    assert writer.rows[-1].status == "rejected"


def test_postgres_writer_reads_the_latest_disposition():
    from decisions.status_log import PostgresStatusLogWriter

    class Cur(_Cursor):
        def execute(self, sql, params=None):
            self.log.append((sql, params))
            self._row = ("approved",)

    log = []
    writer = PostgresStatusLogWriter(lambda: _Conn(Cur(log, False, False)))
    assert writer.latest_disposition("100002") == "approved"
    assert "ORDER BY id DESC LIMIT 1" in log[0][0] and log[0][1] == ("100002",)


@pytest.mark.parametrize("latest", ["manual_review", "approved"])
def test_postgres_attachment_locks_and_rechecks_current_status_on_the_writing_connection(latest):
    from decisions.status_log import PostgresStatusLogWriter, REVIEW_LOCK_NAMESPACE

    class Cur(_Cursor):
        def execute(self, sql, params=None):
            super().execute(sql, params)
            if sql == PostgresStatusLogWriter._AUTOMATED_STATUS:
                self._row = ("manual_review",)
            if sql == PostgresStatusLogWriter._LATEST_DISPOSITION:
                self._row = (latest,)

    log = []
    writer = PostgresStatusLogWriter(lambda: _Conn(Cur(log, False, False)))
    row = StatusRow("late-score", "100002", "manual_review", "decision-recorder", automated_decision=False)
    result = writer.attach_in_review(row)
    assert log[0] == ("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (REVIEW_LOCK_NAMESPACE, row.sk_id_curr))
    queries = [sql for sql, _ in log]
    assert queries[1:3] == [writer._AUTOMATED_STATUS, writer._LATEST_DISPOSITION]
    if latest == "manual_review":
        assert result is RecordResult.INSERTED
        assert queries[3:] == [writer._SQL]
    else:
        assert result is RecordResult.ALREADY_DECIDED
        assert not queries[3:]


def test_decisions_total_counter_tracks_inserted_reasons_and_ignores_duplicates(writer):
    from core.metrics import DECISIONS_TOTAL

    writer.known_applications.update({"100003", "100004"})
    recorder = DecisionRecorder(writer)
    thin_before = DECISIONS_TOTAL.labels(status="manual_review", reason="thin_file")._value.get()
    band_before = DECISIONS_TOTAL.labels(status="approved", reason="score_band")._value.get()
    timeout_before = DECISIONS_TOTAL.labels(status="manual_review", reason="features_incomplete")._value.get()

    assert recorder.handle_decision(_decision("e-thin", status="manual_review", reasons=["thin_file"], score=None)) is RecordResult.INSERTED
    assert recorder.handle_decision(_decision("e-thin", status="manual_review", reasons=["thin_file"], score=None)) is RecordResult.DUPLICATE
    assert recorder.handle_decision({**_decision("e-app", status="approved"), "sk_id_curr": "100003"}) is RecordResult.INSERTED
    assert recorder.handle_timeout({"event_id": "t-inc", "sk_id_curr": "100004", "missing_groups": ["dwh"]}) is RecordResult.INSERTED

    assert DECISIONS_TOTAL.labels(status="manual_review", reason="thin_file")._value.get() == thin_before + 1
    assert DECISIONS_TOTAL.labels(status="approved", reason="score_band")._value.get() == band_before + 1
    assert DECISIONS_TOTAL.labels(status="manual_review", reason="features_incomplete")._value.get() == timeout_before + 1
