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


def _population_rows(y: np.ndarray, proba: np.ndarray, model_version: str, population: str) -> dict[str, list[dict]]:
    return {
        "model_dev_gains": gains_rows(y, proba, model_version),
        "model_dev_summary": [summary_row(y, proba, model_version, population)],
    }


def score_population(bundle: Bundle, frame_path: str | Path, model_version: str, population: str) -> dict[str, list[dict]]:
    features, y = labelled_frame(frame_path)
    return _population_rows(y, bundle.predict(features), model_version, population)


# ---- a holdout that the training run did not stage: rebuilt exactly as train_register.py splits it ----------------
# train_register.py: X, y = select_training_data(read_csv(data), feature_set); train_test_split(X, y, test_size=T,
# random_state=S, stratify=y). The feature set is the bundle's feature_order, so the same columns, the same frame
# order and the same arguments give the same rows. The bundle's own score_bins.json (deciles of the model's scores on
# the real holdout, written at training time) is the proof: a different frame or seed moves the edges.

DEFAULT_TEST_SIZE, DEFAULT_SEED = 0.2, 42  # train_register.py defaults, used when the run did not log its own
EDGE_TOLERANCE = 5e-4  # absolute, on probabilities (booster vs sklearn float32 differences are ~1e-7)
REBUILT_POPULATION = "Kaggle holdout, rebuilt (seed {seed}), verified against bundle score bins"


class HoldoutMismatch(RuntimeError):
    """The rebuilt holdout does not reproduce the bundle's score bins: nothing is published."""


def _number(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def split_settings(params: Mapping[str, Any], lineage: Optional[Mapping[str, Any]] = None) -> tuple[float, int]:
    """``(test_size, seed)`` from the run's MLflow params (``test_size``, ``random_state`` or ``seed``), then
    ``lineage.json`` (``code.seed``), then the training defaults."""
    size = _number(params.get("test_size"))
    seeds = (_number(params.get("random_state")), _number(params.get("seed")),
             _number(((lineage or {}).get("code") or {}).get("seed")))
    seed = next((v for v in seeds if v is not None), None)
    return (size if size is not None and 0 < size < 1 else DEFAULT_TEST_SIZE,
            int(seed) if seed is not None else DEFAULT_SEED)


def rebuild_holdout(source: str | Path, order: Sequence[str], test_size: float, seed: int) -> tuple[pd.DataFrame, np.ndarray]:
    """The held-out model inputs and TARGET of ``source`` (the CSV the champion was trained from), no ids."""
    from sklearn.model_selection import train_test_split

    frame = pd.read_csv(source)
    if TARGET not in frame.columns:
        raise ValueError(f"{TARGET} is missing from {Path(source).name}")
    missing = [c for c in order if c not in frame.columns]
    if missing:
        raise ValueError(f"the training data lacks model inputs: {missing[:5]}")
    X, y = frame[list(order)], frame[TARGET].astype(int)
    _, X_test, _, y_test = train_test_split(X, y, test_size=test_size, random_state=seed, stratify=y)
    return X_test, y_test.to_numpy(dtype=np.int64)


def verify_against_bundle(bundle: Bundle, proba: Sequence[float], tolerance: float = EDGE_TOLERANCE) -> dict:
    """Compare the rebuilt holdout's score deciles and row count with the bundle's ``score_bins.json``.

    Raises :class:`HoldoutMismatch` on a different row count or any edge further than ``tolerance``."""
    from validation import bins

    expected = bundle.score_bins
    got = bins.score_bins(proba)
    if int(expected.get("sample_size", -1)) != int(got["sample_size"]):
        raise HoldoutMismatch(f"rebuilt holdout has {got['sample_size']} rows, the bundle's score bins were built on "
                              f"{expected.get('sample_size')}")
    want, have = [float(e) for e in expected["edges"]], [float(e) for e in got["edges"]]
    if len(want) != len(have):
        raise HoldoutMismatch(f"rebuilt holdout has {len(have)} score edges, the bundle has {len(want)}")
    worst = max((abs(a - b) for a, b in zip(want, have)), default=0.0)
    if worst > tolerance:
        raise HoldoutMismatch(f"rebuilt holdout score edges differ from the bundle by {worst:.6f} (tolerance {tolerance})")
    return {"rows": int(got["sample_size"]), "max_edge_gap": worst}


def rebuilt_scores(bundle: Bundle, source: str | Path, params: Mapping[str, Any],
                   lineage: Optional[Mapping[str, Any]] = None) -> tuple[np.ndarray, np.ndarray, int]:
    """``(y, proba, seed)`` of the rebuilt holdout. Verification comes first: a mismatch raises and nothing is returned."""
    from loguru import logger

    test_size, seed = split_settings(params, lineage)
    X_test, y = rebuild_holdout(source, bundle.order, test_size, seed)
    proba = bundle.predict(X_test)
    verified = verify_against_bundle(bundle, proba)
    logger.info("holdout rebuilt and verified", event="holdout_rebuilt", seed=seed, test_size=test_size, **verified)
    return y, proba, seed


def score_rebuilt(bundle: Bundle, source: str | Path, model_version: str, params: Mapping[str, Any],
                  lineage: Optional[Mapping[str, Any]] = None) -> dict[str, list[dict]]:
    """Rebuild, verify, then score."""
    y, proba, seed = rebuilt_scores(bundle, source, params, lineage)
    return _population_rows(y, proba, model_version, REBUILT_POPULATION.format(seed=seed))


def bin_edge_rows(score_spec: Mapping[str, Any], model_version: str) -> list[dict]:
    """``model_score_bin_edges`` rows from ``score_bins.json``: right-closed bins, open at both ends."""
    from serving_bundle.reporting import range_labels

    edges = [float(e) for e in score_spec["edges"]]
    labels = range_labels(edges)
    return [
        {"model_version": model_version, "bin_order": i + 1,
         "lower": edges[i - 1] if i > 0 else None, "upper": edges[i] if i < len(edges) else None,
         "score_range": labels[i]}
        for i in range(len(edges) + 1)
    ]
