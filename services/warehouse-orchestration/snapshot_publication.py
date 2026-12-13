"""Manifest paths and timestamps shared by warehouse publication and retraining."""

import re
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

_SNAPSHOT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_LEGACY_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}", re.ASCII)


def immutable_manifest_key(pointer: Mapping[str, Any], prefix: str) -> str:
    snapshot_id = pointer.get("snapshot_id")
    if not isinstance(snapshot_id, str) or not _SNAPSHOT_ID.fullmatch(snapshot_id):
        raise ValueError("snapshot pointer has an invalid snapshot_id")
    key = "/".join(filter(None, (prefix.strip("/"), snapshot_id, "manifest.json")))
    if pointer.get("manifest_key") != key:
        raise ValueError("manifest_key must be inside the immutable snapshot prefix and named manifest.json")
    return key


def publication_time(
    pointer: Mapping[str, Any], *, verify_legacy: Callable[[str], bool] | None = None
) -> datetime:
    raw = pointer.get("published_at_utc")
    try:
        if not isinstance(raw, str):
            raise ValueError
        published_at = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("published pointer timestamp is invalid") from exc
    if published_at.tzinfo is None:
        if not _LEGACY_TIMESTAMP.fullmatch(raw) or verify_legacy is None or not verify_legacy(raw):
            raise ValueError("published pointer timestamp must include a timezone or match the warehouse publication ledger")
        published_at = published_at.replace(tzinfo=timezone.utc)
    return published_at.astimezone(timezone.utc)
