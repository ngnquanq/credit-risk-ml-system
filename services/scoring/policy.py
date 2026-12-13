"""Decision policy: turns a probability of default into a decision band (E5).

score = P(default); higher is riskier.
    score <  approve_below                 -> APPROVE       (status approved)
    approve_below <= score <= reject_above -> UNDER_REVIEW  (status manual_review)
    score >  reject_above                  -> REJECT        (status rejected)

When the score cannot be computed the policy never approves: the application goes
to manual review with an explicit reason (E15).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Any, Mapping, Sequence


class DecisionBand(str, Enum):
    APPROVE = "APPROVE"
    UNDER_REVIEW = "UNDER_REVIEW"
    REJECT = "REJECT"


_STATUS = {
    DecisionBand.APPROVE: "approved",
    DecisionBand.UNDER_REVIEW: "manual_review",
    DecisionBand.REJECT: "rejected",
}

SCORE_BAND = "score_band"
FEATURE_DATA_UNAVAILABLE = "feature_data_unavailable"
FEATURES_INCOMPLETE = "features_incomplete"
SCORING_UNAVAILABLE = "scoring_unavailable"
THIN_FILE = "thin_file"


@dataclass(frozen=True)
class Decision:
    band: DecisionBand
    score: float | None
    reasons: tuple[str, ...]
    # Applicant-facing model reason codes (E14); empty for approvals.
    reason_codes: tuple[str, ...] = field(default_factory=tuple)
    # Version of the signed cutoff policy this decision was made under (None when no policy file is in use).
    policy_version: str | None = None

    @property
    def status(self) -> str:
        return _STATUS[self.band]

    def to_event_fields(self) -> dict:
        fields = {
            "band": self.band.value,
            "status": self.status,
            "score": self.score,
            "reasons": list(self.reasons),
            "reason_codes": list(self.reason_codes),
        }
        if self.policy_version:
            fields["policy_version"] = self.policy_version
        return fields


@dataclass(frozen=True)
class DecisionPolicy:
    approve_below: float = 0.25
    reject_above: float = 0.35
    max_reason_codes: int = 4
    # File rules: a thin or missing bureau file and incomplete inputs go to a person (never to an automatic decision).
    thin_file_review: bool = True
    coverage_floor: float = 0.6  # 0 switches the coverage rule off
    policy_version: str | None = None  # written into every decision's metadata when set

    def __post_init__(self) -> None:
        if not 0 < self.approve_below <= self.reject_above < 1:
            raise ValueError(
                "Decision bands must satisfy 0 < approve_below <= reject_above < 1, "
                f"got approve_below={self.approve_below}, reject_above={self.reject_above}"
            )

    def referral_reason(self, segment: str | None, coverage: float | None, returning_customer: bool = False) -> str | None:
        """Why this application must be reviewed before any score is used, or None.

        ``thin_file``: no bureau hit or a thin one, and no history with us (a returning customer has it).
        ``features_incomplete``: share of model inputs with a value is below the floor.
        An unknown segment (the count was not fetched) never triggers the thin-file rule.
        """
        if self.thin_file_review and segment in ("no_hit", "thin") and not returning_customer:
            return THIN_FILE
        if self.coverage_floor > 0 and coverage is not None and coverage < self.coverage_floor:
            return FEATURES_INCOMPLETE
        return None

    @property
    def bands(self) -> dict:
        return {"approve_below": self.approve_below, "reject_above": self.reject_above}

    def decide(self, score: float, reason_codes: Sequence[str] = ()) -> Decision:
        score = float(score)
        if not 0.0 <= score <= 1.0:
            raise ValueError(f"score must be a probability in [0, 1], got {score}")
        if score < self.approve_below:
            return Decision(DecisionBand.APPROVE, score, (SCORE_BAND,), policy_version=self.policy_version)
        band = DecisionBand.REJECT if score > self.reject_above else DecisionBand.UNDER_REVIEW
        return Decision(band, score, (SCORE_BAND,), tuple(reason_codes)[: self.max_reason_codes], self.policy_version)

    def decide_unavailable(self, reason: str = FEATURE_DATA_UNAVAILABLE) -> Decision:
        """No score could be produced: route to a human, never approve."""
        return Decision(DecisionBand.UNDER_REVIEW, None, (reason,), policy_version=self.policy_version)


# ---- the versioned cutoff policy file (Siddiqi, ch. 12) -----------------------------------------------------------
# Cutoffs change only through a signed-off file. The file is read once at start; the service refuses to start on an
# unsigned policy outside dev, so a proposed baseline can never govern real decisions by accident.

POLICY_FIELDS = ("policy_version", "approve_below", "reject_above", "effective_from", "signed_off_by", "signed_off_at", "rationale")
DEV_ENVIRONMENTS = frozenset({"dev", "development", "local", "test"})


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


def policy_from_file(path: str | Path, *, environment: str, max_reason_codes: int = 4, thin_file_review: bool = True,
                     coverage_floor: float = 0.6, today: date | None = None) -> DecisionPolicy:
    """A :class:`DecisionPolicy` from the signed file. Outside dev an unsigned or not yet effective policy is refused."""
    from loguru import logger

    spec = load_policy_file(path)
    dev = environment.strip().lower() in DEV_ENVIRONMENTS
    if not spec.signed:
        if not dev:
            raise PolicyError(f"policy {spec.policy_version} is not signed off (signed_off_by={spec.signed_off_by!r}); "
                              f"refusing to start in environment {environment!r}")
        logger.warning("decision policy is not signed off", event="scoring.policy_unsigned", policy_version=spec.policy_version)
    if not dev and spec.effective_from > (today or date.today()):
        raise PolicyError(f"policy {spec.policy_version} is effective from {spec.effective_from}, not yet in force")
    return DecisionPolicy(
        approve_below=spec.approve_below, reject_above=spec.reject_above, max_reason_codes=max_reason_codes,
        thin_file_review=thin_file_review, coverage_floor=coverage_floor, policy_version=spec.policy_version,
    )


def build_policy(settings: Any) -> DecisionPolicy:
    """The policy the service runs under: the signed file when present, else (dev only) the settings' bands."""
    path = Path(settings.policy_file)
    common = dict(max_reason_codes=settings.max_reason_codes, thin_file_review=settings.thin_file_review,
                  coverage_floor=settings.coverage_floor)
    if path.is_file() or settings.environment.strip().lower() not in DEV_ENVIRONMENTS:
        return policy_from_file(path, environment=settings.environment, **common)
    return DecisionPolicy(approve_below=settings.approve_below, reject_above=settings.reject_above, **common)


def main(argv: list[str] | None = None) -> int:
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="Check the scoring production policy before a release")
    parser.add_argument("path", nargs="?", default="contracts/policy/credit_policy.yaml")
    args = parser.parse_args(argv)
    try:
        policy = policy_from_file(args.path, environment="prod")
    except PolicyError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"Production policy {policy.policy_version} passed the scoring startup gate")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
