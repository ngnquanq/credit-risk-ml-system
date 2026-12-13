"""The development plots draw files from arrays; they are tested with synthetic data (the orchestrator needs optuna)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from sklearn.metrics import precision_recall_curve

pytest.importorskip("matplotlib")
from training import reporting_plots as PLOTS


def data():
    rng = np.random.default_rng(0)
    y = pd.Series(rng.integers(0, 2, 400))
    proba = np.clip(0.3 * y.values + rng.uniform(0, 0.7, 400), 0, 1)
    return y, proba


def test_each_plot_writes_its_file(tmp_path):
    y, proba = data()
    study = SimpleNamespace(trials=[SimpleNamespace(value=v) for v in (0.6, 0.65, None, 0.7)])
    PLOTS.save_optuna_history(study, "xgb", tmp_path)
    assert (tmp_path / "xgb_optuna_history.png").stat().st_size > 0

    metrics = {"Brier": 0.2, "ECE": 0.05}
    out = PLOTS.save_reliability_diagrams(y, proba, proba, metrics, metrics, tmp_path)
    assert out.name == "calibration_comparison.png" and out.stat().st_size > 0

    prec, rec, thr = precision_recall_curve(y, proba)
    out = PLOTS.save_pr_curve(rec, prec, thr, 5, 3, y, 0.5, tmp_path)
    assert out.name == "pr_curve.png" and out.stat().st_size > 0

    m = {"AUC-ROC": 0.7, "AUC-PR": 0.6, "Brier Score": 0.2}
    out = PLOTS.save_final_evaluation(object(), y, proba, (proba >= 0.5).astype(int), m, 0.5, tmp_path)
    assert out.name == "final_evaluation.png" and out.stat().st_size > 0


def test_export_config_preserves_registration_handoff(tmp_path):
    path = tmp_path / "artifacts" / "best_model_config.json"
    PLOTS.export_config(
        winner="xgboost",
        winner_params={"max_depth": 5, "learning_rate": np.float64(0.123456789)},
        scale_pos_weight=2.123456,
        cal_adopted=True,
        baseline_results={"XGBoost (default)": np.array([0.7, 0.8])},
        best_cv_auc=0.81,
        final_metrics={"AUC-ROC": 0.79, "AUC-PR": 0.65, "Brier Score": 0.2, "ECE": 0.05},
        threshold=0.3,
        config_out=path,
    )

    config = json.loads(path.read_text())
    assert config.pop("training_date").endswith("Z")
    assert config == {
        "model_type": "xgboost",
        "hyperparameters": {"max_depth": 5, "learning_rate": 0.123457},
        "calibration_method": "isotonic",
        "calibration_cv": 5,
        "threshold": 0.3,
        "cv_auc_mean": 0.81,
        "cv_auc_std": 0.05,
        "test_auc": 0.79,
        "test_aucpr": 0.65,
        "test_brier": 0.2,
        "test_ece": 0.05,
        "feature_set_version": PLOTS.FEATURE_SET.version,
        "feature_set_sha256": PLOTS.FEATURE_SET.digest,
        "features": PLOTS.FEATURES,
        "cat_features": PLOTS.CAT_COLS,
        "num_features": PLOTS.NUM_COLS,
        "scale_pos_weight": 2.1235,
    }
