"""The per-run validation report (``validation.json``) and the MLflow metrics and tags derived from it.

Holdout metrics are computed on the sample the model never trained on. Out-of-time metrics need a time column and a
later period held out from training. The Home Credit ``application_train`` table has no application date, so training
passes no out-of-time sample and the report says so; nothing is substituted.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from typing import Any, Mapping, Optional, Sequence

from validation import metrics

SCHEMA_VERSION = 1
METRIC_PREFIX = "val_"
TAG_PREFIX = "validation."
OOT_UNAVAILABLE_REASON = (
    "The training table (Home Credit application_train) has no application date, so no later period can be held out. "
    "An out-of-time sample is not simulated."
)


def build_report(
    y_holdout: Sequence[int],
    proba_holdout: Sequence[float],
    *,
    y_oot: Optional[Sequence[int]] = None,
    proba_oot: Optional[Sequence[float]] = None,
    oot_unavailable_reason: str = OOT_UNAVAILABLE_REASON,
    holdout_description: str = "stratified holdout, not used for training",
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    oot: dict[str, Any]
    if y_oot is not None and proba_oot is not None:
        oot = {"available": True, **metrics.summarise(y_oot, proba_oot)}
    else:
        oot = {"available": False, "reason": oot_unavailable_reason}
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "holdout": {"description": holdout_description, **metrics.summarise(y_holdout, proba_holdout)},
        "out_of_time": oot,
        "notes": [
            "Gini = 2 * AUC - 1. KS is the maximum gap between the cumulative score distributions of bads and goods.",
            "calibration lists equal-population bins of the predicted probability: mean predicted against observed bad rate.",
        ],
    }


def _scalar_metrics(prefix: str, section: Mapping[str, Any]) -> dict[str, float]:
    keys = ("auc", "gini", "ks", "brier", "mean_predicted", "observed_default_rate", "calibration_gap", "n")
    return {f"{prefix}{k}": float(section[k]) for k in keys}


def mlflow_metrics(report: Mapping[str, Any]) -> dict[str, float]:
    """``val_*`` metrics for the holdout and ``val_oot_*`` when an out-of-time sample exists."""
    out = _scalar_metrics(METRIC_PREFIX, report["holdout"])
    # The gate reads these names; keep them aligned with validation.gate.
    out[METRIC_PREFIX + "mean_pred"] = out.pop(METRIC_PREFIX + "mean_predicted")
    out[METRIC_PREFIX + "observed_rate"] = out.pop(METRIC_PREFIX + "observed_default_rate")
    oot = report["out_of_time"]
    if oot.get("available"):
        renamed = _scalar_metrics(METRIC_PREFIX + "oot_", oot)
        out.update(renamed)
    return out


def mlflow_tags(report: Mapping[str, Any]) -> dict[str, str]:
    """Run tags. ``validation.approved`` is a model-version tag set by a human reviewer and is never set here."""
    canonical = json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return {
        TAG_PREFIX + "report_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        TAG_PREFIX + "oot_available": "true" if report["out_of_time"].get("available") else "false",
        TAG_PREFIX + "status": "pending_review",
    }


def log_to_mlflow(mlflow: Any, report: Mapping[str, Any], artifact_path: str = "validation") -> None:
    """Log the report, its metrics and tags to the active run. ``mlflow`` is the module (passed in to keep this file import-free)."""
    mlflow.log_dict(dict(report), f"{artifact_path}/validation.json")
    mlflow.log_metrics(mlflow_metrics(report))
    mlflow.set_tags(mlflow_tags(report))
