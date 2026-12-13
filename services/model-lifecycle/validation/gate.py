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

  5b. when ``max_auc_regression`` is set, ``val_auc`` >= the serving champion's ``val_auc`` minus that tolerance; the promoter
     injects the champion's value as ``reference_val_auc`` and a missing value refuses. Off by default: the tolerance is the
     risk owner's choice (docs/03-handoff/E6-fair-governed-model.md, "Model quality criteria").
  6. dual key (ADR-0026, SR 11-7): the model version tags ``signoff.development`` (model owner) and
     ``signoff.model_validation`` (independent validation) are both ``approved``, each has a signer in
     ``signoff.<stage>.by``, the signers differ, and neither is the run's own author (run tags ``mlflow.user`` and
     ``trained_by``, carried here as ``run.mlflow.user`` / ``run.trained_by``). ``signoff.risk_management`` is also
     required, from a third distinct signer, when the version tag ``policy.change`` is ``true``. Versions listed in
     ``grandfathered_versions`` (the champion that predates the rule) are exempt; the promoter only gates a version
     that is about to become champion, so a routed champion is never demoted by this rule.

Challenger promotion does not call this gate (shadow scoring never decides anything, and a challenger needs to run
to produce the evidence a reviewer looks at).

Thresholds are configuration and the defaults are a starting point. Siddiqi (Intelligent Credit Scoring) gives
cut-offs for PSI but none for AUC or calibration gap, so 0.70 and 0.02 are this project's choices, to be set by
model risk. Environment overrides: ``VALIDATION_MIN_AUC``, ``VALIDATION_MAX_CALIBRATION_GAP``,
``VALIDATION_REQUIRE_APPROVAL`` (true/false), ``VALIDATION_MAX_AUC_REGRESSION`` (unset = rule off).
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping, Optional

APPROVED_TAG = "validation.approved"
MODEL_CHECKS_TAG = "validation.model_checks"
DEV_STAGE = "development"
VALIDATION_STAGE = "model_validation"
RISK_STAGE = "risk_management"
POLICY_CHANGE_TAG = "policy.change"
FAIRNESS_REVIEW_TAG = "fairness_review_required"
VERSION_TAG = "registry.version"  # injected by the caller: the version being gated
KFP_TRAINER = "kubeflow"
VALIDATION_EVIDENCE = "validation.evidence"
INDEPENDENT_HOLDOUT = "independent_outer_holdout"
TUNING_EXPOSED = "tuning_exposed"
AUTHOR_TAGS = ("run.mlflow.user", "run.trained_by")  # injected by the promoter from the run's tags
REQUIRED_METRICS = ("val_auc", "val_mean_pred", "val_observed_rate")
REFERENCE_AUC = "reference_val_auc"  # injected by the promoter: val_auc of the champion currently serving


@dataclass(frozen=True)
class Thresholds:
    min_auc: float = 0.70
    max_calibration_gap: float = 0.02
    require_approval: bool = True
    approved_tag: str = APPROVED_TAG
    require_model_checks: bool = False
    require_dual_key: bool = True
    grandfathered_versions: tuple = ("1",)
    max_auc_regression: Optional[float] = None  # off until model risk chooses a tolerance

    def __post_init__(self) -> None:
        for name, value in (("min_auc", self.min_auc), ("max_calibration_gap", self.max_calibration_gap)):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"{name} must be a finite number")
            if not 0 <= value <= 1:
                raise ValueError(f"{name} must be between 0 and 1")
        if self.max_auc_regression is not None:
            value = self.max_auc_regression
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1:
                raise ValueError("max_auc_regression must be a finite number between 0 and 1, or unset")
        if not isinstance(self.require_approval, bool):
            raise ValueError("require_approval must be a boolean")
        if not isinstance(self.require_model_checks, bool):
            raise ValueError("require_model_checks must be a boolean")
        if not isinstance(self.require_dual_key, bool):
            raise ValueError("require_dual_key must be a boolean")
        if isinstance(self.grandfathered_versions, (list, set, frozenset)):
            object.__setattr__(self, "grandfathered_versions", tuple(self.grandfathered_versions))
        if not isinstance(self.grandfathered_versions, tuple) or not all(isinstance(v, str) for v in self.grandfathered_versions):
            raise ValueError("grandfathered_versions must be a list of version strings")
        if not isinstance(self.approved_tag, str) or not self.approved_tag.strip():
            raise ValueError("approved_tag must be a non-empty string")

    @classmethod
    def from_mapping(cls, values: Mapping[str, Any]) -> "Thresholds":
        known = {"min_auc", "max_calibration_gap", "require_approval", "approved_tag", "require_model_checks",
                 "require_dual_key", "grandfathered_versions", "max_auc_regression"}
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
        dual = environ.get("VALIDATION_REQUIRE_DUAL_KEY")
        if dual is not None and dual.strip().lower() not in ("true", "false"):
            raise ValueError("VALIDATION_REQUIRE_DUAL_KEY must be 'true' or 'false'")
        grand = environ.get("VALIDATION_GRANDFATHERED_VERSIONS")
        regression = environ.get("VALIDATION_MAX_AUC_REGRESSION", "").strip()
        return cls(
            max_auc_regression=float(regression) if regression else base.max_auc_regression,
            require_dual_key=base.require_dual_key if dual is None else dual.strip().lower() == "true",
            grandfathered_versions=base.grandfathered_versions if grand is None
            else tuple(v.strip() for v in grand.split(",") if v.strip()),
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


def _signer(tags: Mapping[str, str], stage: str) -> "tuple[bool, str]":
    """``(approved, signer)`` for one stage; the signer is lower-cased and stripped, empty when absent."""
    status = str(tags.get(f"signoff.{stage}", "")).partition("@")[0].strip().lower()
    return status == "approved", str(tags.get(f"signoff.{stage}.by", "")).strip().lower()


def _dual_key_reasons(tags: Mapping[str, str], t: Thresholds) -> "list[str]":
    if str(tags.get(VERSION_TAG, "")).strip() in t.grandfathered_versions:
        return []
    stages = [DEV_STAGE, VALIDATION_STAGE]
    if (
        str(tags.get(POLICY_CHANGE_TAG, "")).strip().lower() == "true"
        or str(tags.get(FAIRNESS_REVIEW_TAG, "")).strip().lower() == "true"
    ):
        stages.append(RISK_STAGE)
    reasons: "list[str]" = []
    signers: "dict[str, str]" = {}
    for stage in stages:
        approved, who = _signer(tags, stage)
        if not approved:
            reasons.append(f"signoff_missing: tag signoff.{stage} must be 'approved' (dual key)")
        elif not who:
            reasons.append(f"signoff_unsigned: tag signoff.{stage}.by must name the signer")
        else:
            signers[stage] = who
    names = list(signers.values())
    if len(set(names)) < len(names):
        reasons.append("signers_not_distinct: each sign-off needs a different person")
    authors = {str(tags.get(k, "")).strip().lower() for k in AUTHOR_TAGS} - {""}
    for stage, who in signers.items():
        if who in authors:
            reasons.append(f"author_signed: signoff.{stage} is signed by the run's own author")
    return reasons


def validation_evidence(tags: Mapping[str, str], metrics: Mapping[str, float]) -> str | None:
    # The historical KFP component always logged bootstrap AUC bounds. Local registration did not.
    if tags.get("training.entrypoint") == KFP_TRAINER or "auc_ci_lower" in metrics:
        if tags.get(VALIDATION_EVIDENCE) == INDEPENDENT_HOLDOUT:
            return INDEPENDENT_HOLDOUT
        return TUNING_EXPOSED
    return tags.get(VALIDATION_EVIDENCE)


def champion_ready(
    tags: Mapping[str, str],
    metrics: Mapping[str, Any],
    thresholds: Optional[Thresholds] = None,
) -> "tuple[bool, list[str]]":
    """``(True, [])`` when the version may become champion, else ``(False, reasons)`` listing every failed rule."""
    t = thresholds or Thresholds()
    reasons: "list[str]" = []

    if validation_evidence(tags, metrics) == TUNING_EXPOSED:
        reasons.append("tuning_exposed: regenerate validation on independent labelled data before approval")

    if t.require_approval and str(tags.get(t.approved_tag, "")).strip().lower() != "true":
        reasons.append(f"not_approved: model version tag {t.approved_tag} must be 'true' (set by a reviewer)")

    values = {name: _number(metrics, name) for name in REQUIRED_METRICS}
    for name, value in values.items():
        if value is None:
            reasons.append(f"missing_metric: {name} (no validation report for this run)")

    auc, mean_pred, observed = values["val_auc"], values["val_mean_pred"], values["val_observed_rate"]
    if auc is not None and auc < t.min_auc:
        reasons.append(f"auc_below_min: val_auc {auc:.4f} < {t.min_auc:.4f}")
    if t.max_auc_regression is not None and auc is not None:
        reference = _number(metrics, REFERENCE_AUC)
        if reference is None:
            reasons.append(f"missing_metric: {REFERENCE_AUC} (the serving champion's val_auc is needed to bound the AUC regression)")
        elif auc < reference - t.max_auc_regression:
            reasons.append(
                f"auc_regression_above_max: val_auc {auc:.4f} is more than {t.max_auc_regression:.4f} below the serving champion {reference:.4f}"
            )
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
    if t.require_dual_key:
        reasons.extend(_dual_key_reasons(tags, t))
    return (not reasons, reasons)
