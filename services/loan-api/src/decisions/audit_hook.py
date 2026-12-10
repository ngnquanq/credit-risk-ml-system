"""Audit hook of the decision recorder (E13): automated decisions go into the hash-chained audit log.

Fail closed: when the audit database is configured and the append fails, the error propagates, the Kafka offset is not
committed and the record is redelivered. It is deliberately not a ValueError, so the consumer loop never mistakes an
audit outage for a malformed event. A redelivery appends a second audit event with the same event_id.
"""

from __future__ import annotations

import asyncio
from typing import Callable, Optional

from audit.writer import AuditEvent, AuditWriter

ACTOR = "decision-recorder"


class AuditUnavailable(RuntimeError):
    """The decision could not be written to the audit log."""


def make_audit_hook(writer: AuditWriter, public_id: Callable[[str], Optional[str]], run: Callable = asyncio.run):
    """Adapts the async ``AuditWriter`` to the recorder's ``(action, sk_id_curr, details)`` hook.

    The audit log addresses applications by their public id (ADR-0014); the internal customer key is not stored.
    ``run`` must reuse one event loop when the writer holds a connection pool (``asyncio.Runner().run``).
    """

    def hook(action: str, sk_id_curr: str, details: dict) -> None:
        try:
            event = AuditEvent(
                actor_sub=ACTOR, actor_realm="service", actor_roles=("service",), action=action,
                resource_type="application", resource_id=public_id(sk_id_curr) or "unknown", outcome="allowed",
                details=details,
            )
            run(writer.record(event))
        except Exception as exc:
            raise AuditUnavailable(f"audit append failed: {type(exc).__name__}") from exc

    return hook
