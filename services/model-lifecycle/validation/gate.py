"""The champion gate: may this model version become champion?

Pure Python, standard library only, so the promoter can import it without numpy or MLflow:

    from validation.gate import champion_ready, Thresholds
    ok, reasons = champion_ready(version.tags, run.data.metrics, Thresholds.from_env())

Rules (all must hold):
  1. the MLflow *model version* tag ``validation.approved`` equals ``"true"`` (set by a human reviewer);
  2. the validation metrics exist (``val_auc``, ``val_mean_pred``, ``val_observed_rate``), so a run without
     validation.json cannot be promoted;
  3. ``val_auc`` >= ``min_auc``;
  4. ``|val_mean_pred - val_observed_rate|`` <= ``max_calibration_gap`` (absolute difference of probabilities);
  5. the run tag ``validation.model_checks`` is not ``failed``: the directional (monotonicity) probes and the per-slice
     AUC floors of ``validation/model_checks.py`` passed. When ``require_model_checks`` is true a missing tag also
     refuses (a run trained before the checks existed has no evidence). The run's metrics carry ``val_checks_*`` and
     the artifact ``validation/model_checks.json`` lists every feature and slice.

Challenger promotion does not call this gate (shadow scoring never decides anything, and a challenger needs to run
to produce the evidence a reviewer looks at).

Thresholds are configuration and the defaults are a starting point. Siddiqi (Intelligent Credit Scoring) gives
cut-offs for PSI but none for AUC or calibration gap, so 0.70 and 0.02 are this project's choices, to be set by
model risk. Environment overrides: ``VALIDATION_MIN_AUC``, ``VALIDATION_MAX_CALIBRATION_GAP``,
``VALIDATION_REQUIRE_APPROVAL`` (true/false).
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping, Optional

APPROVED_TAG = "validation.approved"
MODEL_CHECKS_TAG = "validation.model_checks"
REQUIRED_METRICS = ("val_auc", "val_mean_pred", "val_observed_rate")


@dataclass(frozen=True)
class Thresholds:
    min_auc: float = 0.70
    max_calibration_gap: float = 0.02
    require_approval: bool = True
    approved_tag: str = APPROVED_TAG
    require_model_checks: bool = False

    def __post_init__(self) -> None:
        for name, value in (("min_auc", self.min_auc), ("max_calibration_gap", self.max_calibration_gap)):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"{name} must be a finite number")
            if not 0 <= value <= 1:
                raise ValueError(f"{name} must be between 0 and 1")
        if not isinstance(self.require_approval, bool):
            raise ValueError("require_approval must be a boolean")
        if not isinstance(self.require_model_checks, bool):
            raise ValueError("require_model_checks must be a boolean")
        if not isinstance(self.approved_tag, str) or not self.approved_tag.strip():
            raise ValueError("approved_tag must be a non-empty string")

    @classmethod
    def from_mapping(cls, values: Mapping[str, Any]) -> "Thresholds":
        known = {"min_auc", "max_calibration_gap", "require_approval", "approved_tag", "require_model_checks"}
        unknown = set(values) - known
        if unknown:
            raise ValueError(f"Unknown threshold keys: {sorted(unknown)}")
        return cls(**dict(values))

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "Thresholds":
        base = cls()
        flag = environ.get("VALIDATION_REQUIRE_APPROVAL")
        if flag is not None and flag.strip().lower() not in ("true", "false"):
            raise ValueError("VALIDATION_REQUIRE_APPROVAL must be 'true' or 'false'")
        checks = environ.get("VALIDATION_REQUIRE_MODEL_CHECKS")
        if checks is not None and checks.strip().lower() not in ("true", "false"):
            raise ValueError("VALIDATION_REQUIRE_MODEL_CHECKS must be 'true' or 'false'")
        return cls(
            require_model_checks=base.require_model_checks if checks is None else checks.strip().lower() == "true",
            min_auc=float(environ.get("VALIDATION_MIN_AUC", base.min_auc)),
            max_calibration_gap=float(environ.get("VALIDATION_MAX_CALIBRATION_GAP", base.max_calibration_gap)),
            require_approval=base.require_approval if flag is None else flag.strip().lower() == "true",
        )


def _number(metrics: Mapping[str, Any], name: str) -> Optional[float]:
    value = metrics.get(name)
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(number) else number


def champion_ready(
    tags: Mapping[str, str],
    metrics: Mapping[str, Any],
    thresholds: Optional[Thresholds] = None,
) -> "tuple[bool, list[str]]":
    """``(True, [])`` when the version may become champion, else ``(False, reasons)`` listing every failed rule."""
    t = thresholds or Thresholds()
    reasons: "list[str]" = []

    if t.require_approval and str(tags.get(t.approved_tag, "")).strip().lower() != "true":
        reasons.append(f"not_approved: model version tag {t.approved_tag} must be 'true' (set by a reviewer)")

    values = {name: _number(metrics, name) for name in REQUIRED_METRICS}
    for name, value in values.items():
        if value is None:
            reasons.append(f"missing_metric: {name} (no validation report for this run)")

    auc, mean_pred, observed = values["val_auc"], values["val_mean_pred"], values["val_observed_rate"]
    if auc is not None and auc < t.min_auc:
        reasons.append(f"auc_below_min: val_auc {auc:.4f} < {t.min_auc:.4f}")
    if mean_pred is not None and observed is not None:
        gap = abs(mean_pred - observed)
        if gap > t.max_calibration_gap:
            reasons.append(
                f"calibration_gap_above_max: |mean predicted {mean_pred:.4f} - observed {observed:.4f}| "
                f"= {gap:.4f} > {t.max_calibration_gap:.4f}"
            )
    checks = str(tags.get(MODEL_CHECKS_TAG, "")).strip().lower()
    if checks == "failed":
        reasons.append(f"model_checks_failed: tag {MODEL_CHECKS_TAG} is 'failed' (see validation/model_checks.json on the run)")
    elif checks != "passed" and t.require_model_checks:
        reasons.append(f"model_checks_missing: tag {MODEL_CHECKS_TAG} is not 'passed' (no model-behaviour checks for this run)")
    return (not reasons, reasons)
