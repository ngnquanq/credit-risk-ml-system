"""E13: automated decisions reach the audit log under the public application id, and an audit outage fails closed."""

import pytest

from audit.writer import InMemoryAuditWriter
from decisions.audit_hook import AuditUnavailable, make_audit_hook
from decisions.recorder import DecisionRecorder
from decisions.status_log import InMemoryStatusLogWriter

EVENT = {"event_id": "ev:1", "sk_id_curr": 100001, "status": "approved", "band": "low", "score": 0.1}


def test_decision_is_audited_under_the_public_id():
    audit = InMemoryAuditWriter()
    recorder = DecisionRecorder(InMemoryStatusLogWriter(), audit=make_audit_hook(audit, lambda key: "pub-1"))
    recorder.handle_decision(dict(EVENT))
    (event,) = audit.events
    assert (event["action"], event["resource_type"], event["resource_id"]) == ("decision", "application", "pub-1")
    assert event["actor_realm"] == "service" and event["details"]["status"] == "approved"
    assert "100001" not in str(event)


def test_audit_outage_records_nothing_and_is_not_treated_as_a_malformed_event():
    class Broken:
        async def record(self, event):
            raise ValueError("database down")

    writer = InMemoryStatusLogWriter()
    recorder = DecisionRecorder(writer, audit=make_audit_hook(Broken(), lambda key: "pub-1"))
    with pytest.raises(AuditUnavailable) as caught:
        recorder.handle_decision(dict(EVENT))
    assert not isinstance(caught.value, (ValueError, KeyError))
    assert writer.rows == []
