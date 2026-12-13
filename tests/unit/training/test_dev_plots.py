"""The development plots draw files from arrays; they are tested with synthetic data (the orchestrator needs optuna)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from sklearn.metrics import precision_recall_curve

pytest.importorskip("matplotlib")
SPEC = importlib.util.spec_from_file_location(
    "dev_plots", Path(__file__).resolve().parents[3] / "services/model-lifecycle/training/dev_plots.py"
)
PLOTS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PLOTS)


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
