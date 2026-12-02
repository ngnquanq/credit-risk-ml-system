"""Applicant-facing texts for reason codes (E14).

Two catalogs: the model's principal reasons for a rejection (``reasons.yaml``) and the plain-language
cause of a referral to a person (``referral_reasons.yaml``). Both live in the feature catalog.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Iterable, Mapping, Sequence

from feature_catalog import REASONS_FILE

_REFERRALS = REASONS_FILE.with_name("referral_reasons.yaml")
MAX_REASONS = 4
_FALLBACK = {
    "en": "Your application needs further review",
    "vi": "Hồ sơ của bạn cần được xem xét thêm",
}
_HUMAN_REJECTION = {
    "en": "A credit officer reviewed your application and could not approve it",
    "vi": "Chuyên viên tín dụng đã xem xét và không thể phê duyệt hồ sơ của bạn",
}
_REFERRAL_FALLBACK = {
    "en": "A credit officer will review the application",
    "vi": "Chuyên viên tín dụng sẽ xem xét hồ sơ",
}


def _load(path) -> dict:
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


@lru_cache(maxsize=1)
def _texts() -> dict:
    return _load(REASONS_FILE)


@lru_cache(maxsize=1)
def _referral_texts() -> dict:
    return _load(_REFERRALS)


def known_codes() -> set[str]:
    """Every code with an applicant-facing text, for the catalog completeness test."""
    return set(_texts()) | set(_referral_texts())


def _dedup(codes: Iterable[str], limit: int) -> list[str]:
    seen: list[str] = []
    for code in codes:
        if code and code not in seen:
            seen.append(code)
    return seen[:limit]


def reason_texts(codes: Sequence[str], locale: str = "vi", limit: int = MAX_REASONS) -> list[dict]:
    """[{code, text}] for at most ``limit`` distinct codes in the given order; unknown codes get a generic text, never a raw code."""
    texts = _texts()
    return [{"code": c, "text": texts.get(c, {}).get(locale) or _FALLBACK.get(locale, _FALLBACK["en"])}
            for c in _dedup(codes, limit)]


def referral_text(code: str | None, locale: str = "vi") -> list[dict]:
    """The one plain-language reason a person reviews the application, as [{code, text}]."""
    code = code or "score_band"
    text = _referral_texts().get(code, {}).get(locale) or _REFERRAL_FALLBACK.get(locale, _REFERRAL_FALLBACK["en"])
    return [{"code": code, "text": text}]


def applicant_reasons(status: str, rows: Sequence[tuple[str, Mapping | None]], locale: str = "vi") -> list[dict]:
    """What the applicant sees next to the decision.

    ``rows`` is the status log, oldest first, as (status, metadata). A rejection shows the model's principal
    reasons from the last row that carries them (up to four, distinct, in the model's order, risk-raising only
    because the scorer emits nothing else). A referral shows why a person reviews it. An approval shows nothing.
    """
    if status == "rejected":
        for row_status, meta in reversed(rows):
            if row_status != "rejected":
                continue
            evidence = meta or {}
            codes = list(evidence.get("reason_codes") or [])
            if codes:
                return reason_texts(codes, locale)
            if evidence.get("reviewer") or evidence.get("kind") == "override":
                return [{"code": "human_review", "text": _HUMAN_REJECTION.get(locale, _HUMAN_REJECTION["en"])}]
            break
        return []
    if status == "manual_review":
        for row_status, meta in rows:
            reasons = list((meta or {}).get("reasons") or [])
            if row_status == "manual_review" and reasons:
                return referral_text(str(reasons[0]), locale)
        return referral_text(None, locale)
    return []
