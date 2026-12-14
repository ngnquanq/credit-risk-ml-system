"""An audit failure after the operational commit is logged, not raised."""

import asyncio

from audit.writer import AuditEvent, InMemoryAuditWriter, record_after_commit


class FailingWriter:
    async def record(self, event):
        raise RuntimeError("audit database unavailable")


def _event():
    return AuditEvent(actor_sub="u", actor_realm="staff", actor_roles=("underwriter",), action="review_recorded",
                      resource_type="application", resource_id="1", outcome="allowed", details={"event_id": "review:abc"})


def test_a_failing_writer_does_not_raise_after_commit():
    asyncio.run(record_after_commit(FailingWriter(), _event()))


def test_a_working_writer_still_records_the_event():
    writer = InMemoryAuditWriter()
    asyncio.run(record_after_commit(writer, _event()))
    assert [e["action"] for e in writer.events] == ["review_recorded"]
