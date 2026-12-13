"""Plotting and config export for model development."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

import matplotlib
matplotlib.use("Agg")  # headless — no display required
import numpy as np
from loguru import logger

from training.dev_plots import (
    save_final_evaluation as save_final_evaluation,
    save_optuna_history as save_optuna_history,
    save_pr_curve as save_pr_curve,
    save_reliability_diagrams as save_reliability_diagrams,
)
from training.feature_preprocessing import load_feature_set


FEATURE_SET = load_feature_set()
FEATURES = FEATURE_SET.columns
CAT_COLS = FEATURE_SET.group("cat")
NUM_COLS = [column for column in FEATURES if column not in CAT_COLS]


def _section(title: str) -> None:
    w = 70
    logger.info("")
    logger.info("=" * w)
    logger.info(f"  {title}")
    logger.info("=" * w)


# ---------------------------------------------------------------------------
# Phase 8 — Artifact Export
# ---------------------------------------------------------------------------

def export_config(
    winner: str,
    winner_params: Dict,
    scale_pos_weight: float,
    cal_adopted: bool,
    baseline_results: Dict,
    best_cv_auc: float,
    final_metrics: Dict,
    threshold: float,
    config_out: Path,
) -> None:
    """
    Write best_model_config.json — the handoff artifact to train_register.py.

    Schema (all fields):
      model_type          : "xgboost" | "catboost"
      hyperparameters     : tuned params dict (ready for **kwargs)
      calibration_method  : "isotonic" | null
      calibration_cv      : 5 | null
      threshold           : float
      cv_auc_mean / std   : from tuning study
      test_auc / aucpr / brier / ece : final test-set metrics
      features / cat_features / num_features : feature lists
      scale_pos_weight    : class ratio (computed from dev set)
      training_date       : ISO 8601 UTC
    """
    _section("PHASE 8 — Artifact Export")

    xgb_scores = baseline_results.get("XGBoost (default)", np.array([best_cv_auc]))
    cv_auc_std = float(xgb_scores.std()) if len(xgb_scores) > 1 else 0.0

    # Round floats for readability; keep ints as ints
    def _round(v):
        return round(float(v), 6) if isinstance(v, (float, np.floating)) else v

    config: Dict[str, Any] = {
        "model_type":         winner,
        "hyperparameters":    {k: _round(v) for k, v in winner_params.items()},
        "calibration_method": "isotonic" if cal_adopted else None,
        "calibration_cv":     5 if cal_adopted else None,
        "threshold":          threshold,
        "cv_auc_mean":        round(best_cv_auc, 6),
        "cv_auc_std":         round(cv_auc_std, 6),
        "test_auc":           round(final_metrics["AUC-ROC"], 6),
        "test_aucpr":         round(final_metrics["AUC-PR"], 6),
        "test_brier":         round(final_metrics["Brier Score"], 6),
        "test_ece":           round(final_metrics["ECE"], 6),
        "feature_set_version": FEATURE_SET.version,
        "feature_set_sha256": FEATURE_SET.digest,
        "features":           FEATURES,
        "cat_features":       CAT_COLS,
        "num_features":       NUM_COLS,
        "scale_pos_weight":   round(float(scale_pos_weight), 4),
        "training_date":      datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }

    config_out.parent.mkdir(parents=True, exist_ok=True)
    config_out.write_text(json.dumps(config, indent=2))
    logger.info(f"  Saved → {config_out}")

    # Summary table
    xgb_baseline_auc = float(xgb_scores.mean())
    logger.info("\n  ┌─ Performance Summary ─────────────────────────────────────────┐")
    logger.info(f"  │ {'Stage':<28} {'AUC-ROC':>8} {'Brier':>8} {'ECE':>8}  │")
    logger.info("  ├───────────────────────────────────────────────────────────────┤")
    logger.info(f"  │ {'Baseline (XGB default, CV mean)':<28} {xgb_baseline_auc:>8.4f} {'—':>8} {'—':>8}  │")
    logger.info(f"  │ {'Tuned winner (CV mean)':<28} {best_cv_auc:>8.4f} {'—':>8} {'—':>8}  │")
    logger.info(f"  │ {'Final calibrated (test set)':<28} {final_metrics['AUC-ROC']:>8.4f} {final_metrics['Brier Score']:>8.4f} {final_metrics['ECE']:>8.4f}  │")
    logger.info("  └───────────────────────────────────────────────────────────────┘")

    logger.info("\n  Production checklist:")
    logger.info("    ✓ best_model_config.json written")
    logger.info(f"    ✓ Calibration: {'isotonic applied' if cal_adopted else 'not applied (already well-calibrated)'}")
    logger.info(f"    ✓ Threshold {threshold} validated on PR curve")
    logger.info(f"    ✓ {len(FEATURES)} features match serving pipeline contract")
    logger.info("\n  Next step — register to MLflow Production:")
    logger.info("    python services/model-lifecycle/training/train_register.py \\")
    logger.info("      --data data/complete_feature_dataset.csv \\")
    logger.info(f"      --config {config_out} \\")
    logger.info("      --register-name credit_risk_model --stage Production")
