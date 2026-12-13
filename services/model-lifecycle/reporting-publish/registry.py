"""Model versions and sign-offs from requested aliases, routed assignments, version tags and run metrics."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Optional

from validation.gate import TUNING_EXPOSED, validation_evidence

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
    evidence = validation_evidence({**dict(run.data.tags), **tags}, metrics)
    approved = str(tags.get("validation.approved", "")).lower() == "true" and evidence != TUNING_EXPOSED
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
        "promoted_at": None,  # Legacy physical column. Current activation comes from routing.
        "validation_evidence": evidence,
        "parity_gap": parity_gap,
    }


def requested_versions(client: Any, model_name: str) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for alias in ALIASES:
        try:
            found[alias] = client.get_model_version_by_alias(model_name, alias)
        except Exception as exc:  # an unset alias is normal
            if "RESOURCE_DOES_NOT_EXIST" in str(exc) or "not found" in str(exc).lower():
                continue
            raise
    return found


def assignment_rows(environment: str, routing: dict, requested: dict[str, Any], observed_at: datetime) -> list[dict]:
    rows = []
    for role in ("champion", "challenger", "previous"):
        rows.append({
            "environment": environment, "role": role,
            "model_version": str(routing[role]) if routing.get(role) is not None else None,
            "activated_at": _stamp(routing.get("champion_activated_at")) if role == "champion" else None,
        })
    for alias in ALIASES:
        rows.append({
            "environment": environment, "role": f"requested_{alias}",
            "model_version": str(requested[alias].version) if alias in requested else None,
            "activated_at": None,
        })
    timestamp = observed_at.strftime("%Y-%m-%d %H:%M:%S.%f")
    for row in rows:
        row["generated_at"] = timestamp
    return rows
