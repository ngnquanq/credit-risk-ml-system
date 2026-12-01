"""Development gains from the champion's own serving bundle.

The scoring path is the serving one: ``preprocessing.transform`` with the frozen ``preprocess.json`` and the saved
booster (``xgboost.ubj``). Nothing is fitted here. Only aggregates leave this module: no row, id or input value.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import numpy as np
import pandas as pd

from preprocessing import transform
from validation import metrics

TARGET = "TARGET"
PARITY_ROWS_COLUMN = "proba"


class Bundle:
    """The files of ``serving/`` that scoring needs. Loaded once."""

    def __init__(self, directory: str | Path):
        import xgboost

        root = Path(directory)
        self.params = json.loads((root / "preprocess.json").read_text(encoding="utf-8"))
        self.order = json.loads((root / "feature_order.json").read_text(encoding="utf-8"))
        if self.order != self.params.get("feature_order"):
            raise ValueError("feature_order.json disagrees with preprocess.json")
        self.score_bins = json.loads((root / "score_bins.json").read_text(encoding="utf-8"))
        self.root = root
        self._booster = xgboost.Booster()
        self._booster.load_model(root / "xgboost.ubj")

    def predict(self, frame: pd.DataFrame) -> np.ndarray:
        missing = [c for c in self.order if c not in frame.columns]
        if missing:
            raise ValueError(f"the labelled frame lacks model inputs: {missing[:5]}")
        return self._booster.inplace_predict(transform(self.params, frame[self.order])).astype(np.float64)

    def parity_gap(self) -> Optional[float]:
        """Largest |probability - golden probability| over the bundle's golden rows (the offline parity check)."""
        golden_path = self.root / "golden.parquet"
        if not golden_path.exists():
            return None
        golden = pd.read_parquet(golden_path)
        return float(np.max(np.abs(self.predict(golden) - golden[PARITY_ROWS_COLUMN].to_numpy())))


def gains_rows(y: Sequence[int], proba: Sequence[float], model_version: str, deciles: int = 10) -> list[dict]:
    """Deciles of equal size, riskiest first. ``cum_*_pct`` are percentages of all bads and all goods captured so far."""
    y_arr, p_arr = np.asarray(y, dtype=np.float64), np.asarray(proba, dtype=np.float64)
    if y_arr.shape != p_arr.shape or y_arr.size < deciles:
        raise ValueError("y and proba must have the same length and at least one row per decile")
    n_bad = float((y_arr == 1).sum())
    n_good = float((y_arr == 0).sum())
    if n_bad == 0 or n_good == 0:
        raise ValueError("both classes are needed for gains")
    order = np.argsort(-p_arr, kind="mergesort")
    rows, cum_bad, cum_good = [], 0.0, 0.0
    for number, chunk in enumerate(np.array_split(order, deciles), start=1):
        bads = float(y_arr[chunk].sum())
        cum_bad += bads
        cum_good += len(chunk) - bads
        rows.append({
            "model_version": model_version, "decile": number, "applications": int(len(chunk)), "bads": int(bads),
            "bad_rate": bads / len(chunk), "cum_bad_pct": 100.0 * cum_bad / n_bad, "cum_good_pct": 100.0 * cum_good / n_good,
        })
    return rows


def summary_row(y: Sequence[int], proba: Sequence[float], model_version: str, population: str) -> dict:
    m = metrics.summarise(y, proba)
    return {"model_version": model_version, "population": population, "applications": m["n"],
            "auc": m["auc"], "gini": m["gini"], "ks": m["ks"]}


def labelled_frame(path: str | Path) -> tuple[pd.DataFrame, np.ndarray]:
    frame = pd.read_parquet(path)
    if TARGET not in frame.columns:
        raise ValueError(f"{TARGET} is missing from the labelled frame")
    return frame.drop(columns=[TARGET]), frame[TARGET].to_numpy(dtype=np.int64)


def score_population(bundle: Bundle, frame_path: str | Path, model_version: str, population: str) -> dict[str, list[dict]]:
    features, y = labelled_frame(frame_path)
    proba = bundle.predict(features)
    return {
        "model_dev_gains": gains_rows(y, proba, model_version),
        "model_dev_summary": [summary_row(y, proba, model_version, population)],
    }


def bin_edge_rows(score_spec: Mapping[str, Any], model_version: str) -> list[dict]:
    """``model_score_bin_edges`` rows from ``score_bins.json``: right-closed bins, open at both ends."""
    from monitoring.publish import range_labels

    edges = [float(e) for e in score_spec["edges"]]
    labels = range_labels(edges)
    return [
        {"model_version": model_version, "bin_order": i + 1,
         "lower": edges[i - 1] if i > 0 else None, "upper": edges[i] if i < len(edges) else None,
         "score_range": labels[i]}
        for i in range(len(edges) + 1)
    ]
