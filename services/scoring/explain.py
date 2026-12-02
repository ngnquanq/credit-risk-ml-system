"""Per-decision explanations (E14).

Triton's FIL backend returns per-feature SHAP values (``treeshap_output``) next to the
probability. They are mapped to the model's input columns and turned into
applicant-facing reason codes through the feature catalog's reason map (shipped in the
model bundle as ``reason_map.json``). Everything here is pure: no model runtime needed.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Sequence

import numpy as np

# Triton returns float32, so attributions match the margin of the float32 probability to about 1e-4.
ADDITIVITY_TOLERANCE = 1e-3


@dataclass(frozen=True)
class ReasonMap:
    """feature -> reason code, for explainable features only (protected, sensitive and proxies excluded)."""

    codes: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path | str) -> "ReasonMap":
        path = Path(path)
        if not path.exists():
            return cls({})
        return cls(dict(json.loads(path.read_text(encoding="utf-8"))))


def reason_codes_from_contributions(
    contributions: Mapping[str, float], reason_map: ReasonMap, limit: int = 4
) -> list[str]:
    """Risk-raising contributions grouped by reason code, largest first.

    Contributions are TreeSHAP values, which are measured against the model's expected output over its
    development data: a positive value is distance above the population average, so only risk-increasing
    factors can qualify (Siddiqi ch. 10: principal reasons are the largest shortfalls against the average).
    Several features sharing one code (for example the three external scores) count once, summed.

    Features without a code (or excluded from reasons) never become reasons, even
    when their contribution is the largest.
    """
    totals: dict[str, float] = {}
    for feature, value in contributions.items():
        code = reason_map.codes.get(feature)
        if code is None or value <= 0:
            continue
        totals[code] = totals.get(code, 0.0) + float(value)
    # Largest first; equal totals fall back to the code so the order is stable between runs.
    return [code for code, _ in sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]]


@dataclass(frozen=True)
class Explanation:
    base_value: float
    margin: float
    contributions: dict
    reason_codes: list
    additive_ok: bool

    def to_event_fields(self) -> dict:
        return {
            "contributions": {k: round(v, 6) for k, v in self.contributions.items()},
            "explanation": {
                "base_value": round(self.base_value, 6),
                "margin": round(self.margin, 6),
                "additive_ok": self.additive_ok,
            },
        }


def logit(probability: float) -> float:
    p = min(max(float(probability), 1e-7), 1.0 - 1e-7)
    return math.log(p / (1.0 - p))


def explanation_from_treeshap(
    treeshap_row: Sequence[float],
    feature_order: Sequence[str],
    probability: float,
    reason_map: ReasonMap,
    limit: int = 4,
    tolerance: float = ADDITIVITY_TOLERANCE,
) -> Explanation:
    """Build the explanation from one Triton ``treeshap_output`` row.

    The row holds one value per feature in ``feature_order`` plus the bias in the last
    column; together they sum to the raw margin, which is ``logit(probability)``. When the
    row is not additive the attributions are not trusted and no reason codes are given.
    A row of the wrong length raises ``ValueError``.
    """
    row = np.asarray(treeshap_row, dtype=np.float64).ravel()
    n = len(feature_order)
    if row.size != n + 1:
        raise ValueError(f"treeshap row has {row.size} values, expected {n + 1}")
    contributions = {name: float(value) for name, value in zip(feature_order, row[:n])}
    base = float(row[n])
    margin = logit(probability)
    additive_ok = abs(float(row.sum()) - margin) < tolerance
    codes = reason_codes_from_contributions(contributions, reason_map, limit) if additive_ok else []
    return Explanation(base, margin, contributions, codes, additive_ok)


__all__: Sequence[str] = [
    "ADDITIVITY_TOLERANCE",
    "Explanation",
    "ReasonMap",
    "explanation_from_treeshap",
    "logit",
    "reason_codes_from_contributions",
]
