"""Reason-code catalog for overrides of an automated decision (ADR-0025).

The catalog is ``contracts/reason-codes/override.yaml``. The API image copies it to ``/app/reason_codes``; a different
file can be named with ``APP_OVERRIDE_REASON_CODES_FILE``.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

DIRECTIONS = ("high_side", "low_side")


def _catalog_path() -> Path:
    named = os.environ.get("APP_OVERRIDE_REASON_CODES_FILE")
    if named:
        return Path(named)
    image = Path("/app/reason_codes/override.yaml")
    if image.is_file():
        return image
    return Path(__file__).resolve().parents[4] / "contracts" / "reason-codes" / "override.yaml"


@lru_cache(maxsize=1)
def catalog() -> dict[str, dict]:
    import yaml

    doc = yaml.safe_load(_catalog_path().read_text(encoding="utf-8")) or {}
    return dict(doc.get("codes") or {})


def allowed(code: str, direction: str) -> bool:
    entry = catalog().get(code)
    return entry is not None and direction in entry.get("directions", DIRECTIONS)


def listing(locale: str = "en") -> list[dict]:
    """[{code, category, directions, text}] for the portal's dropdown."""
    return [
        {"code": code, "category": entry["category"], "directions": list(entry.get("directions", DIRECTIONS)),
         "text": entry.get(locale) or entry["en"]}
        for code, entry in catalog().items()
    ]
