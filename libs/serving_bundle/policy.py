"""Parse the versioned cutoff policy shared by scoring and model reporting."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Mapping


POLICY_FIELDS = ("policy_version", "approve_below", "reject_above", "effective_from", "signed_off_by", "signed_off_at", "rationale")


class PolicyError(ValueError):
    """The policy file is missing, malformed or not signed off for this environment."""


@dataclass(frozen=True)
class PolicyFile:
    policy_version: str
    approve_below: float
    reject_above: float
    effective_from: date
    signed_off_by: str
    signed_off_at: datetime | None
    rationale: str

    @property
    def signed(self) -> bool:
        """Signed means a named approver and a sign-off date, and an approver that is not a placeholder."""
        who = self.signed_off_by.strip().lower()
        return bool(who) and "proposed" not in who and self.signed_off_at is not None


def _as_date(value: Any, name: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise PolicyError(f"policy file: {name} must be a date, got {value!r}") from exc


def _as_datetime(value: Any, name: str) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise PolicyError(f"policy file: {name} must be a timestamp, got {value!r}") from exc


def parse_policy(raw: Mapping[str, Any]) -> PolicyFile:
    missing = [k for k in POLICY_FIELDS if k not in raw]
    if missing:
        raise PolicyError(f"policy file lacks {missing}")
    version = str(raw["policy_version"]).strip()
    if not version:
        raise PolicyError("policy file: policy_version is empty")
    try:
        approve_below, reject_above = float(raw["approve_below"]), float(raw["reject_above"])
    except (TypeError, ValueError) as exc:
        raise PolicyError("policy file: approve_below and reject_above must be numbers") from exc
    if not 0 < approve_below <= reject_above < 1:
        raise PolicyError(f"policy file: need 0 < approve_below <= reject_above < 1, got {approve_below}, {reject_above}")
    return PolicyFile(
        policy_version=version, approve_below=approve_below, reject_above=reject_above,
        effective_from=_as_date(raw["effective_from"], "effective_from"),
        signed_off_by=str(raw["signed_off_by"] or ""), signed_off_at=_as_datetime(raw["signed_off_at"], "signed_off_at"),
        rationale=str(raw["rationale"] or "").strip(),
    )


def load_policy_file(path: str | Path) -> PolicyFile:
    import yaml

    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise PolicyError(f"policy file {str(path)!r} cannot be read: {exc.strerror or exc}") from exc
    except yaml.YAMLError as exc:
        raise PolicyError(f"policy file {str(path)!r} is not valid YAML") from exc
    if not isinstance(raw, Mapping):
        raise PolicyError(f"policy file {str(path)!r} must be a mapping")
    return parse_policy(raw)
