"""Bins that describe a reference population: the score deciles and one bin set per model input.

``score_bins.json`` and ``feature_bins.json`` travel with the serving bundle. The monitoring job bins live
traffic with the same edges and compares shares (PSI for the score, CSI for each input).

Numeric bins are right-closed: bin ``i`` holds ``edges[i-1] < x <= edges[i]``, the first bin has no lower
bound and the last no upper bound. ``np.searchsorted(edges, x, side="left")`` returns that index.

Ties: when many values are identical, quantile edges repeat. Repeated edges are merged, so a column
can end with fewer than the requested bins. The result records the requested and the final count.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

SCHEMA_VERSION = 1
N_SCORE_BINS = 10
MISSING = "__missing__"
UNSEEN = "__unseen__"
MAX_CATEGORIES = 100
MIN_SAMPLE = 10


def _clean_edges(values: np.ndarray) -> list[float]:
    """Strictly increasing, finite edges."""
    unique = np.unique(values[np.isfinite(values)])
    return [float(v) for v in unique]


def quantile_edges(values: Sequence[float] | np.ndarray, n_bins: int = N_SCORE_BINS) -> list[float]:
    """Interior edges (n_bins - 1 at most) that cut ``values`` into equal-population bins. Duplicates are merged."""
    array = np.asarray(values, dtype=np.float64)
    array = array[~np.isnan(array)]
    if array.size == 0:
        return []
    levels = np.arange(1, n_bins) / n_bins
    edges = _clean_edges(np.quantile(array, levels))
    # An edge equal to the maximum leaves an empty last bin; keep it only if something sits above it.
    return [edge for edge in edges if edge < array.max()]


def assign(values: Sequence[float] | np.ndarray, edges: Sequence[float]) -> np.ndarray:
    """Bin index of each value for right-closed ``edges``. NaN gets ``len(edges) + 1`` (the missing bin)."""
    array = np.asarray(values, dtype=np.float64)
    index = np.searchsorted(np.asarray(edges, dtype=np.float64), array, side="left")
    return np.where(np.isnan(array), len(edges) + 1, index)


def _shares(index: np.ndarray, size: int) -> list[float]:
    counts = np.bincount(index, minlength=size)[:size].astype(np.float64)
    total = counts.sum()
    return [float(c / total) if total else 0.0 for c in counts]


def score_bins(proba: Sequence[float] | np.ndarray, n_bins: int = N_SCORE_BINS, *, sample: str = "") -> dict:
    """Equal-population bins of the model's P(default) on a reference sample (Siddiqi: 10 bins of 10 percent)."""
    array = np.asarray(proba, dtype=np.float64)
    array = array[~np.isnan(array)]
    if array.size < MIN_SAMPLE:
        raise ValueError(f"Need at least {MIN_SAMPLE} scores to build bins, got {array.size}")
    edges = quantile_edges(array, n_bins)
    size = len(edges) + 1
    shares = _shares(assign(array, edges), size)
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "score_bins",
        "sample": sample,
        "sample_size": int(array.size),
        "n_bins_requested": int(n_bins),
        "n_bins": size,
        "merged_ties": size < n_bins,
        "edges": edges,
        "target_share": [1.0 / n_bins] * size,
        "expected_share": shares,
        "method": (
            "Interior edges are the 10%..90% quantiles (numpy linear interpolation) of P(default) on the sample. "
            "Bins are right-closed. Repeated edges are merged, so n_bins can be below n_bins_requested. "
            "expected_share is the share of the sample that actually falls in each bin and is the PSI baseline."
        ),
    }


def _numeric_bins(column: pd.Series, n_bins: int) -> dict:
    values = pd.to_numeric(column, errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan)
    edges = quantile_edges(values, n_bins)
    size = len(edges) + 2  # numeric bins, then the missing bin
    finite = values[np.isfinite(values)]
    return {
        "type": "numeric",
        "edges": edges,
        # Quantile edges are for CSI, not validity bounds. Keep observed finite extrema
        # separately so input quality can identify values outside the training domain.
        "minimum": float(finite.min()) if finite.size else None,
        "maximum": float(finite.max()) if finite.size else None,
        "expected_share": _shares(assign(values, edges), size),
    }


def _category_key(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, np.integer, np.floating)):
        return repr(float(value))
    return str(value)


def _categorical_keys(column: pd.Series) -> pd.Series:
    keys = column.map(_category_key)
    return keys.where(column.notna(), MISSING)


def _categorical_bins(column: pd.Series) -> dict:
    keys = _categorical_keys(column)
    shares = keys.value_counts(normalize=True)
    kept = shares.head(MAX_CATEGORIES)
    categories = sorted(kept.index, key=lambda key: (-kept[key], key))
    expected = [float(kept[key]) for key in categories]
    return {
        "type": "categorical",
        "categories": categories,
        "expected_share": expected + [float(max(0.0, 1.0 - sum(expected)))],  # last = UNSEEN (rare, not kept)
    }


def feature_bins(
    frame: pd.DataFrame,
    columns: Sequence[str],
    categorical: Sequence[str] = (),
    n_bins: int = N_SCORE_BINS,
    *,
    sample: str = "",
) -> dict:
    """Bins for each raw model input, from ``frame`` (the training sample, raw values, before any clipping).

    Numeric: deciles, plus a last bin for missing values. Categorical: one bin per category seen (most frequent
    first, at most ``MAX_CATEGORIES``), a ``__missing__`` category when nulls exist, and a last ``__unseen__``
    bin that holds categories never seen (expected share 0, or the rare categories dropped by the cap).
    """
    if len(frame) < MIN_SAMPLE:
        raise ValueError(f"Need at least {MIN_SAMPLE} rows to build bins, got {len(frame)}")
    cats = set(categorical)
    specs = {c: (_categorical_bins(frame[c]) if c in cats else _numeric_bins(frame[c], n_bins)) for c in columns}
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "feature_bins",
        "sample": sample,
        "sample_size": int(len(frame)),
        "n_bins_requested": int(n_bins),
        "features": specs,
        "method": (
            "Numeric: right-closed decile edges on raw values, duplicates merged, NaN in its own last bin. "
            "Categorical: shares per category, NaN as __missing__, unseen categories in the last bin. "
            "Used by the monitoring job for CSI."
        ),
    }


def actual_shares(spec: Mapping[str, Any], values: pd.Series) -> list[float]:
    """Shares of ``values`` over one entry of ``feature_bins['features']``, in the order of its ``expected_share``."""
    if spec["type"] == "numeric":
        numbers = pd.to_numeric(values, errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan)
        return _shares(assign(numbers, spec["edges"]), len(spec["edges"]) + 2)
    categories = list(spec["categories"])
    lookup = {name: i for i, name in enumerate(categories)}
    index = _categorical_keys(values).map(lambda key: lookup.get(key, len(categories))).to_numpy(dtype=np.int64)
    return _shares(index, len(categories) + 1)


def score_shares(spec: Mapping[str, Any], proba: Sequence[float] | np.ndarray) -> list[float]:
    """Shares of ``proba`` over ``score_bins`` edges (NaN values are dropped)."""
    array = np.asarray(proba, dtype=np.float64)
    array = array[~np.isnan(array)]
    return _shares(assign(array, spec["edges"]), len(spec["edges"]) + 1)
