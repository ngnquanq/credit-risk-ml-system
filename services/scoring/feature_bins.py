"""Decision-time bin codes of the model inputs, for the monitoring job's CSI.

``feature_bins.json`` travels with the bundle (training reference sample: edges or categories per input and the
expected shares). Scoring has the applicant's inputs in hand when it decides, so it records which bin each input fell
in, as a small integer per feature. Codes only: no raw value, no identifier. The monitoring job counts the codes per
model version and compares the shares with the bundle's expected shares, so CSI no longer needs the warehouse to hold
the applicant (a new applicant is not in it) and cannot be changed afterwards by a restated feature.

The bin rules are those of ``validation/bins.py`` (``assign`` and ``actual_shares``) and must stay identical to them:
numeric bins are right-closed on the edges with a last bin for missing; categorical bins are the listed categories,
``__missing__`` when listed, and one last bin for anything unseen. ``tests/unit/scoring/test_feature_bin_codes.py``
checks the two against each other.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Optional

MISSING = "__missing__"


def _category_key(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return repr(float(value))
    return str(value)


def _absent(value: Any) -> bool:
    return value is None or (isinstance(value, float) and math.isnan(value))


def bin_code(spec: Mapping[str, Any], value: Any) -> int:
    if spec["type"] == "numeric":
        edges = spec["edges"]
        try:
            number = float(value)
        except (TypeError, ValueError):
            number = math.nan
        if math.isnan(number):
            return len(edges) + 1
        low, high = 0, len(edges)  # searchsorted(edges, number, side="left")
        while low < high:
            mid = (low + high) // 2
            if edges[mid] < number:
                low = mid + 1
            else:
                high = mid
        return low
    categories = list(spec["categories"])
    key = MISSING if _absent(value) else _category_key(value)
    return categories.index(key) if key in categories else len(categories)


def bin_codes(row: Mapping[str, Any], spec: Optional[Mapping[str, Any]]) -> Optional[dict[str, int]]:
    """One code per input in ``feature_bins['features']``; None when the bundle has no feature bins."""
    if not spec:
        return None
    return {name: bin_code(feature, row.get(name)) for name, feature in spec["features"].items()}
