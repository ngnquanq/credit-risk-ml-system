"""Discrimination and calibration metrics on numpy / pandas only (no scikit-learn), so the monitoring image stays small.

AUC is the Mann-Whitney statistic with average ranks for ties. Gini = 2 * AUC - 1. KS is the largest gap between the
cumulative score distributions of bads and goods. Brier is the mean squared error of the probability.
"""

from __future__ import annotations

from typing import Any, Sequence

import numpy as np
import pandas as pd

from validation import bins


def _arrays(y: Sequence[int], proba: Sequence[float]) -> tuple[np.ndarray, np.ndarray]:
    y_arr = np.asarray(y, dtype=np.float64)
    p_arr = np.asarray(proba, dtype=np.float64)
    if y_arr.shape != p_arr.shape or y_arr.ndim != 1:
        raise ValueError("y and proba must be 1-D arrays of the same length")
    if np.isnan(y_arr).any() or np.isnan(p_arr).any():
        raise ValueError("y and proba must not contain NaN")
    return y_arr, p_arr


def _both_classes(y: np.ndarray) -> None:
    if not ((y == 1).any() and (y == 0).any()):
        raise ValueError("Both classes are needed to compute AUC and KS")


def auc(y: Sequence[int], proba: Sequence[float]) -> float:
    y_arr, p_arr = _arrays(y, proba)
    _both_classes(y_arr)
    ranks = pd.Series(p_arr).rank(method="average").to_numpy()
    n_pos = float((y_arr == 1).sum())
    n_neg = float(len(y_arr) - n_pos)
    return float((ranks[y_arr == 1].sum() - n_pos * (n_pos + 1) / 2) / (n_pos * n_neg))


def gini(auc_value: float) -> float:
    return 2.0 * auc_value - 1.0


def ks(y: Sequence[int], proba: Sequence[float]) -> float:
    y_arr, p_arr = _arrays(y, proba)
    _both_classes(y_arr)
    order = np.argsort(p_arr, kind="mergesort")
    sorted_p, sorted_y = p_arr[order], y_arr[order]
    # Evaluate the gap only where the score changes, so tied scores do not create a false gap.
    last_of_value = np.r_[sorted_p[1:] != sorted_p[:-1], True]
    cum_bad = np.cumsum(sorted_y == 1) / (sorted_y == 1).sum()
    cum_good = np.cumsum(sorted_y == 0) / (sorted_y == 0).sum()
    return float(np.max(np.abs(cum_bad - cum_good)[last_of_value]))


def brier(y: Sequence[int], proba: Sequence[float]) -> float:
    y_arr, p_arr = _arrays(y, proba)
    return float(np.mean((p_arr - y_arr) ** 2))


def calibration_table(y: Sequence[int], proba: Sequence[float], n_bins: int = bins.N_SCORE_BINS) -> list[dict[str, Any]]:
    """Mean predicted P(default) against the observed bad rate in each equal-population bin of the prediction."""
    y_arr, p_arr = _arrays(y, proba)
    edges = bins.quantile_edges(p_arr, n_bins)
    index = bins.assign(p_arr, edges)
    rows = []
    for position in range(len(edges) + 1):
        mask = index == position
        count = int(mask.sum())
        rows.append(
            {
                "bin": position + 1,
                "upper_edge": edges[position] if position < len(edges) else None,
                "count": count,
                "mean_predicted": float(p_arr[mask].mean()) if count else None,
                "observed_bad_rate": float(y_arr[mask].mean()) if count else None,
            }
        )
    return rows


def summarise(y: Sequence[int], proba: Sequence[float]) -> dict[str, Any]:
    y_arr, p_arr = _arrays(y, proba)
    area = auc(y_arr, p_arr)
    mean_pred, observed = float(p_arr.mean()), float(y_arr.mean())
    return {
        "n": int(len(y_arr)),
        "n_bad": int(y_arr.sum()),
        "auc": area,
        "gini": gini(area),
        "ks": ks(y_arr, p_arr),
        "brier": brier(y_arr, p_arr),
        "mean_predicted": mean_pred,
        "observed_default_rate": observed,
        "calibration_gap": abs(mean_pred - observed),
        "calibration": calibration_table(y_arr, p_arr),
    }
