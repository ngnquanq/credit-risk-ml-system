"""Fit and apply the model-input preprocessing. See the package docstring.

Semantics (these reproduce the former sklearn ColumnTransformer exactly):

* Output column order is the group order below, and within a group the order given in ``spec``.
* Numeric groups: clip to the 0.1 % and 99.9 % quantiles (pandas ``interpolation="nearest"``, NaN
  ignored) fitted on the training frame, then fill missing values. ``num_other`` and
  ``num_prev_ratio`` fill with the median of the *clipped* training values; ``num_prev_other`` fills
  with 0. A column that is entirely missing in training is not clipped and fills with 0.
* ``cat``: a missing value becomes the most frequent training category (ties go to the smallest
  value). Categories are coded 0..n-1 in sorted order. A category unseen in training codes -1.

Precision: statistics are computed and applied in float64, then the matrix is cast to float32.
XGBoost and Triton FIL both read float32, so float32 is what the model actually sees.
"""

from __future__ import annotations

from collections import Counter
import hashlib
import json
import math
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

SCHEMA_VERSION = 1

# Output order of the groups, and how each one fills missing values.
GROUPS = ("num_other", "num_prev_ratio", "num_prev_other", "cat")
_NUMERIC_FILL = {"num_other": "median", "num_prev_ratio": "median", "num_prev_other": "zero"}

QUANTILE_LOW = 0.001
QUANTILE_HIGH = 0.999
UNKNOWN_CODE = -1


def _key(value: Any) -> str:
    """JSON object key for a category. Numbers collapse so that 1 and 1.0 are the same category."""
    if isinstance(value, str):
        return value
    return repr(float(value))


def _columns_in_order(spec: Mapping[str, Sequence[str]]) -> list[tuple[str, str]]:
    unknown = set(spec) - set(GROUPS)
    if unknown:
        raise ValueError(f"Unknown preprocessing groups: {sorted(unknown)}")
    pairs = [(group, column) for group in GROUPS for column in spec.get(group, ())]
    names = [column for _, column in pairs]
    if len(set(names)) != len(names):
        raise ValueError("A column appears more than once in the preprocessing spec")
    return pairs


def _numeric(frame: pd.DataFrame, column: str) -> np.ndarray:
    return pd.to_numeric(frame[column], errors="raise").to_numpy(dtype=np.float64, na_value=np.nan)


def _bound(value: float) -> float | None:
    return None if math.isnan(value) else float(value)


def fit(frame: pd.DataFrame, spec: Mapping[str, Sequence[str]]) -> dict:
    """Freeze the preprocessing statistics from the training frame.

    ``spec`` maps each group in :data:`GROUPS` to its raw column names. Returns JSON-serialisable
    params; ``params["feature_order"]`` is the column order of :func:`transform`.
    """
    pairs = _columns_in_order(spec)
    missing = [column for _, column in pairs if column not in frame]
    if missing:
        raise ValueError(f"Missing columns: {missing}")
    numeric: dict[str, dict] = {}
    categorical: dict[str, dict] = {}
    for group, column in pairs:
        if group == "cat":
            categorical[column] = _fit_categorical(frame[column])
        else:
            numeric[column] = _fit_numeric(frame, column, _NUMERIC_FILL[group])
    return {
        "schema_version": SCHEMA_VERSION,
        "feature_order": [column for _, column in pairs],
        "groups": {group: list(spec.get(group, ())) for group in GROUPS},
        "numeric": numeric,
        "categorical": categorical,
        "unknown_code": UNKNOWN_CODE,
    }


def _fit_numeric(frame: pd.DataFrame, column: str, fill: str) -> dict:
    series = pd.Series(_numeric(frame, column))
    low = _bound(series.quantile(QUANTILE_LOW, interpolation="nearest"))
    high = _bound(series.quantile(QUANTILE_HIGH, interpolation="nearest"))
    clipped = series.clip(low, high).to_numpy()
    observed = clipped[~np.isnan(clipped)]
    if fill == "median" and observed.size:
        impute = float(np.median(observed))
    else:
        impute = 0.0
    return {"clip_low": low, "clip_high": high, "impute": impute}


def _fit_categorical(series: pd.Series) -> dict:
    values = [value for value in series.tolist() if not pd.isna(value)]
    counts = Counter(values)
    fill = None
    if counts:
        top = max(counts.values())
        fill = _key(min(value for value, count in counts.items() if count == top))
    return {
        "codes": {_key(value): code for code, value in enumerate(sorted(counts))},
        "fill": fill,
    }


def transform(params: Mapping[str, Any], frame: pd.DataFrame) -> np.ndarray:
    """Apply frozen params to raw inputs. Returns float32, columns in ``params["feature_order"]``.

    Extra columns in ``frame`` are ignored; a missing one raises.
    """
    if params.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"Unsupported preprocessing schema_version: {params.get('schema_version')!r}")
    order = params["feature_order"]
    missing = [column for column in order if column not in frame]
    if missing:
        raise ValueError(f"Missing columns: {missing}")
    unknown = params["unknown_code"]
    out = np.empty((len(frame), len(order)), dtype=np.float64)
    for position, column in enumerate(order):
        if column in params["numeric"]:
            out[:, position] = _apply_numeric(params["numeric"][column], _numeric(frame, column))
        else:
            out[:, position] = _apply_categorical(params["categorical"][column], frame[column], unknown)
    return out.astype(np.float32)


def _apply_numeric(stats: Mapping[str, Any], values: np.ndarray) -> np.ndarray:
    low, high = stats["clip_low"], stats["clip_high"]
    if low is not None:
        values = np.where(values < low, low, values)
    if high is not None:
        values = np.where(values > high, high, values)
    return np.where(np.isnan(values), stats["impute"], values)


def _apply_categorical(stats: Mapping[str, Any], series: pd.Series, unknown: int) -> np.ndarray:
    codes = stats["codes"]
    fill = stats["fill"]
    result = np.empty(len(series), dtype=np.float64)
    for index, value in enumerate(series.tolist()):
        if pd.isna(value):
            result[index] = unknown if fill is None else codes[fill]
        else:
            result[index] = codes.get(_key(value), unknown)
    return result


def params_digest(params: Mapping[str, Any]) -> str:
    """sha256 of the canonical JSON of the params (sorted keys, no whitespace, NaN rejected)."""
    canonical = json.dumps(params, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
