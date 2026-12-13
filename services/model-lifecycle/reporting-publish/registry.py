"""Model versions and sign-offs from the MLflow registry (aliases, version tags, run metrics)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Optional

STAGES = ("development", "model_validation", "risk_management", "post_implementation_review")
ALIASES = ("champion", "challenger")
OPEN, APPROVED, REJECTED = "open", "approved", "rejected"
_STATUSES = {APPROVED, REJECTED}


def _stamp(value: Any) -> Optional[str]:
    """MLflow timestamps are epoch milliseconds, tags are ISO text; return 'YYYY-MM-DD HH:MM:SS' UTC or None."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):
            moment = datetime.fromtimestamp(float(value) / 1000.0, tz=timezone.utc)
        else:
            moment = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
            moment = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OverflowError, OSError):
        return None


def sign_off_rows(version: str, tags: Mapping[str, str]) -> list[dict]:
    """Tag ``signoff.<stage>`` holds ``approved`` or ``rejected``, optionally ``@<ISO time>``; ``signoff.<stage>.at`` also works.
    A missing, empty or unknown value is ``open``."""
    rows = []
    for stage in STAGES:
        raw = str(tags.get(f"signoff.{stage}", "")).strip()
        status_text, _, when = raw.partition("@")
        status = status_text.strip().lower()
        status = status if status in _STATUSES else OPEN
        signed_at = _stamp(when or tags.get(f"signoff.{stage}.at")) if status != OPEN else None
        rows.append({"model_version": version, "stage": stage, "status": status, "signed_at": signed_at})
    return rows


def _metric(metrics: Mapping[str, float], name: str) -> Optional[float]:
    value = metrics.get(name)
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def version_row(mv: Any, alias: str, run: Any, parity_gap: Optional[float], feature_set_name: Optional[str]) -> dict:
    tags, metrics = dict(getattr(mv, "tags", None) or {}), dict(run.data.metrics)
    approved = str(tags.get("validation.approved", "")).lower() == "true"
    return {
        "model_version": str(mv.version),
        "alias": alias,
        "auc": _metric(metrics, "val_auc"),
        "gini": _metric(metrics, "val_gini"),
        "ks": _metric(metrics, "val_ks"),
        "feature_set_name": feature_set_name,
        "feature_set_sha256": run.data.tags.get("feature_set_sha256") or tags.get("feature_set_sha256"),
        "validated_by": (tags.get("validation.approved_by") or None) if approved else None,
        "validated_at": _stamp(tags.get("validation.approved_at")) if approved else None,
        "promoted_at": _stamp(tags.get("promoted_at") or getattr(mv, "last_updated_timestamp", None)),
        "parity_gap": parity_gap,
    }


def alias_rows(model_name: str, assignments: Mapping[str, str], observed_at: datetime) -> list[dict]:
    """Emit both keys so removing an alias clears its previous assignment."""
    return [
        {"model_name": model_name, "alias": alias, "model_version": assignments.get(alias),
         "observed_at": observed_at.isoformat(sep=" ", timespec="microseconds")}
        for alias in ALIASES
    ]


def aliased_versions(client: Any, model_name: str, assignments: Mapping[str, str]) -> list[tuple[Any, str]]:
    """Fetch the versions pinned by the alias snapshot, preferring champion for a version holding both."""
    found = {}
    for alias in ALIASES:
        version = assignments.get(alias)
        if version is not None and version not in found:
            found[version] = (client.get_model_version(model_name, version), alias)
    return list(found.values())
