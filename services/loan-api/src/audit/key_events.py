"""Audit events for key operations (E13, O4): who did what to which key id. Never key material.

Actions: pii_rewrap (KEK wrap/rewrap runs), hmac_key_version_change, signing_key_rotation, key_backup,
key_restore_drill. ``key_ids`` are short ids such as ``k2``, ``h2`` or a Keycloak ``kid``; anything that looks like
key material (long, or containing ':' or '=') is refused.
"""

from __future__ import annotations

import re
from typing import Iterable

from .writer import AuditEvent

KEY_ACTIONS = frozenset({"pii_rewrap", "hmac_key_version_change", "signing_key_rotation", "key_backup",
                         "key_restore_drill"})
_KEY_ID = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def _check_ids(key_ids: Iterable[str]) -> list[str]:
    ids = sorted({str(k) for k in key_ids})
    for k in ids:
        if not _KEY_ID.fullmatch(k):
            raise ValueError("key id does not look like an id; refusing to audit possible key material")
    return ids


def key_operation_event(action: str, *, actor: str, key_ids: Iterable[str], outcome: str = "allowed",
                        resource_id: str = "", **details) -> AuditEvent:
    """Build the audit event. ``actor`` is e.g. ``ops:alice`` or ``service:signing-key-rotation``."""
    if action not in KEY_ACTIONS:
        raise ValueError(f"unknown key action {action!r}")
    ids = _check_ids(key_ids)
    clean = {"key_ids": ids, "key_action": action, **{k: v for k, v in details.items() if v is not None}}
    realm = "service"
    return AuditEvent(
        actor_sub=actor[:64], actor_realm=realm, actor_roles=("ops",), action=action,
        resource_type="key", resource_id=(resource_id or ",".join(ids) or action)[:128], outcome=outcome,
        details=clean,
    )


async def record_key_operation(audit_url: str, event: AuditEvent) -> None:
    """Append one event to the hash-chained trail through the audit writer role."""
    from sqlalchemy.ext.asyncio import create_async_engine

    from .writer import PostgresAuditWriter

    engine = create_async_engine(audit_url)
    try:
        await PostgresAuditWriter(engine).record(event)
    finally:
        await engine.dispose()
