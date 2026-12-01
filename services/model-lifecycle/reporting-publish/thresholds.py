"""Parse and validate ``thresholds.yaml`` into the rows of ``model_monitoring.reporting_thresholds``."""

from __future__ import annotations

from datetime import date, datetime
import math
from pathlib import Path
from typing import Any, Mapping

import yaml

KEYS = {"measure", "investigate", "act", "agreed_by", "agreed_at"}
PROPOSED = "proposed"


class ThresholdError(ValueError):
    pass


def _number(entry: Mapping[str, Any], key: str) -> float:
    value = entry.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ThresholdError(f"{entry.get('measure')!r}: {key} must be a finite number >= 0")
    return float(value)


def parse(document: Mapping[str, Any]) -> list[dict]:
    entries = document.get("thresholds") if isinstance(document, Mapping) else None
    if not isinstance(entries, list) or not entries:
        raise ThresholdError("thresholds must be a non-empty list")
    rows, seen = [], set()
    for entry in entries:
        if not isinstance(entry, Mapping) or set(entry) != KEYS:
            raise ThresholdError(f"each threshold needs exactly the keys {sorted(KEYS)}")
        measure = entry["measure"]
        if not isinstance(measure, str) or not measure.strip() or measure in seen:
            raise ThresholdError(f"measure must be a unique non-empty string, got {measure!r}")
        seen.add(measure)
        investigate, act = _number(entry, "investigate"), _number(entry, "act")
        if investigate >= act:
            raise ThresholdError(f"{measure}: investigate must be below act")
        agreed_by, agreed_at = entry["agreed_by"], entry["agreed_at"]
        if not isinstance(agreed_by, str) or not agreed_by.strip():
            raise ThresholdError(f"{measure}: agreed_by must be a name or 'proposed'")
        if agreed_by == PROPOSED and agreed_at is not None:
            raise ThresholdError(f"{measure}: a proposed value has no agreement date")
        if agreed_at is not None and not isinstance(agreed_at, (date, datetime)):
            raise ThresholdError(f"{measure}: agreed_at must be a date or null")
        stamp = None if agreed_at is None else datetime(agreed_at.year, agreed_at.month, agreed_at.day).strftime("%Y-%m-%d %H:%M:%S")
        rows.append({"measure": measure, "investigate": investigate, "act": act, "agreed_by": agreed_by, "agreed_at": stamp})
    return rows


def load(path: str | Path) -> list[dict]:
    return parse(yaml.safe_load(Path(path).read_text(encoding="utf-8")))
