"""Population and characteristic stability indexes (Siddiqi, Intelligent Credit Scoring, ch. 12 and 14).

    PSI = sum over bins of (actual - expected) * ln(actual / expected)

``expected`` is the reference share (development sample), ``actual`` the share in the period monitored. CSI is the same
arithmetic applied to one input. A bin with a share of exactly 0 would make the logarithm infinite, so shares below
``EPSILON`` are raised to ``EPSILON`` before the formula. They are not renormalised; the effect is below 1e-3 in total
for realistic bin counts. Siddiqi does not prescribe a floor; 1e-4 is this project's choice.

Reading (the source states these cut-offs; NotebookLM summary of ch. 12 and 14, quote not independently verified):
below 0.10 no significant change, 0.10 to below 0.25 a small shift to investigate, 0.25 or above a significant shift.
"""

from __future__ import annotations

import math
from typing import Sequence

EPSILON = 1e-4
STABLE_BELOW = 0.10
SHIFT_ABOVE = 0.25

STABLE, INVESTIGATE, SHIFT = "stable", "investigate", "shift"


def psi(expected: Sequence[float], actual: Sequence[float], epsilon: float = EPSILON) -> float:
    if len(expected) != len(actual):
        raise ValueError(f"Bin counts differ: expected {len(expected)}, actual {len(actual)}")
    total = 0.0
    for e, a in zip(expected, actual):
        e, a = max(float(e), epsilon), max(float(a), epsilon)
        total += (a - e) * math.log(a / e)
    return total


def status(value: float) -> str:
    """stable below 0.10, investigate from 0.10 to below 0.25, shift at 0.25 or above."""
    if value < STABLE_BELOW:
        return STABLE
    if value < SHIFT_ABOVE:
        return INVESTIGATE
    return SHIFT
