"""How complete the model inputs are, and what kind of bureau file the applicant has.

Both are read from the features already fetched for scoring (same Feast call, no extra lookup):

- ``assess_coverage``: present / required over the input groups an applicant of this kind can have (ADR-0024: the
  application form, bureau and external scores for everyone; internal history groups only for a returning customer),
  the raw share over all inputs, and the expected groups that are missing entirely (derived from the feature names).
- ``bureau_segment``: ``no_hit`` (no trade lines), ``thin`` (fewer than ``thin_below`` trade lines; Siddiqi, Intelligent
  Credit Scoring, ch. 6, p. 106) or ``thick``. The count is the bureau aggregate ``BUREAU_TOTAL_COUNT`` that the Flink
  bureau job already writes to the online store. ``None`` means the count was not fetched, so nothing can be said.

Codes and counts only: nothing here carries applicant data.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping, Optional, Sequence

NO_HIT = "no_hit"
THIN = "thin"
THICK = "thick"
SEGMENTS = (NO_HIT, THIN, THICK)

# First match wins; everything else is the applicant's own application. Group names are codes for dashboards.
_GROUP_PREFIXES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("external_scores", ("EXT_SOURCE_",)),
    ("bureau", ("BUREAU_", "TOTAL_MONTHS", "TOTAL_DPD", "TOTAL_SEVERE", "WORST_", "AVG_DPD", "AVG_ON_TIME",
                "COUNT_BUREAUS", "OVERALL_", "CLIENT_HAS_")),
    ("previous_application", ("PREV_",)),
    ("pos_cash", ("POS_",)),
)
APPLICATION = "application"
# Every applicant can have these; any other group is internal history with us.
ALWAYS_EXPECTED = frozenset({APPLICATION, "bureau", "external_scores"})


def feature_group(name: str) -> str:
    upper = name.upper()
    for group, prefixes in _GROUP_PREFIXES:
        if upper.startswith(prefixes):
            return group
    return APPLICATION


def _present(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, float) and math.isnan(value):
        return False
    return True


@dataclass(frozen=True)
class Coverage:
    present: int
    required: int
    missing_groups: tuple[str, ...]
    present_all: int = 0
    required_all: int = 0

    @property
    def ratio(self) -> float:
        """Share over the expected groups; this is what the policy floor reads."""
        return round(self.present / self.required, 4) if self.required else 1.0

    @property
    def ratio_all(self) -> float:
        """Raw share over every model input, whatever the applicant's history."""
        return round(self.present_all / self.required_all, 4) if self.required_all else 1.0


def assess_coverage(row: Mapping[str, Any], feature_order: Sequence[str], returning_customer: bool = False) -> Coverage:
    """Present over expected inputs; a group is missing when none of its inputs has a value."""
    groups: dict[str, list[bool]] = {}
    for name in feature_order:
        groups.setdefault(feature_group(name), []).append(_present(row.get(name)))
    expected = {g: f for g, f in groups.items() if returning_customer or g in ALWAYS_EXPECTED}
    present = sum(sum(flags) for flags in expected.values())
    required = sum(len(flags) for flags in expected.values())
    missing = tuple(sorted(group for group, flags in expected.items() if not any(flags)))
    return Coverage(present, required, missing, sum(sum(f) for f in groups.values()), len(feature_order))


def bureau_trades(row: Mapping[str, Any], feature: str) -> Optional[int]:
    """Trade-line count from the online store; None when it was not fetched at all or is not a number."""
    if feature not in row:
        return None
    value = row[feature]
    if not _present(value):
        return 0  # fetched, and the store holds nothing for this applicant: no bureau record
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return None


def bureau_segment(trades: Optional[int], thin_below: int) -> Optional[str]:
    if trades is None:
        return None
    if trades <= 0:
        return NO_HIT
    return THIN if trades < thin_below else THICK
