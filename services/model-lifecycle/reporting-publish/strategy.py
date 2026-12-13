"""Strategy curve and policy recommendation over the labelled holdout (Siddiqi, Intelligent Credit Scoring, ch. 12).

Pure functions over ``y`` (1 = bad) and ``proba`` (P(default), higher is riskier). A cutoff here is ``approve_below``:
applications scoring under it are approved and the review band is ``[cutoff, cutoff + width]``. Nothing in this module
changes the policy: it only describes what each candidate cutoff would have done on the holdout, and marks the current one.
Only aggregates leave this module.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import numpy as np

CUTOFF_START, CUTOFF_STOP, CUTOFF_STEP = 0.02, 0.60, 0.01
APPROVAL_TOLERANCE = 0.005   # an anchor "keeps" the approval rate within half a percentage point
BAD_RATE_TOLERANCE = 0.0005  # and the bad rate within 0.05 percentage points
ANCHOR_CURRENT = "current_policy"
ANCHOR_KEEP_APPROVAL = "keep_approval_rate_lowest_bad_rate"
ANCHOR_KEEP_BAD_RATE = "keep_bad_rate_highest_approval_rate"
ANCHOR_REVIEW_CAPACITY = "review_capacity_widest_band"
_EPS = 1e-9


def read_policy(path: str | Path) -> dict[str, Any]:
    """The cutoff policy file as plain values, parsed by the same code the scoring service uses at start."""
    from serving_bundle.policy import PolicyError, load_policy_file

    try:
        parsed = load_policy_file(path)
    except PolicyError as exc:
        raise ValueError(str(exc)) from exc
    return {
        "policy_version": parsed.policy_version, "approve_below": parsed.approve_below, "reject_above": parsed.reject_above,
        "effective_from": parsed.effective_from, "signed_off_by": parsed.signed_off_by, "signed_off_at": parsed.signed_off_at,
        "rationale": parsed.rationale,
    }


def _ts(value: Any) -> Optional[str]:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return f"{value.isoformat()} 00:00:00"
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).strftime("%Y-%m-%d %H:%M:%S")


def policy_version_rows(policy: Mapping[str, Any]) -> list[dict]:
    by = str(policy["signed_off_by"] or "")
    at = _ts(policy["signed_off_at"])
    signed = bool(by.strip()) and "proposed" not in by.lower() and at is not None
    return [{
        "policy_version": str(policy["policy_version"]), "approve_below": float(policy["approve_below"]),
        "reject_above": float(policy["reject_above"]), "effective_from": str(_ts(policy["effective_from"]))[:10],
        "signed_off_by": by, "signed_off_at": at, "is_signed": int(signed), "rationale": " ".join(str(policy["rationale"]).split()),
    }]


def candidate_cutoffs(start: float = CUTOFF_START, stop: float = CUTOFF_STOP, step: float = CUTOFF_STEP) -> list[float]:
    n = int(round((stop - start) / step)) + 1
    return [round(start + i * step, 4) for i in range(n)]


def _point(y: np.ndarray, proba: np.ndarray, approve_below: float, reject_above: float) -> dict:
    """Approval, bad rate of the approved and referral share for one ``(approve_below, reject_above)`` pair."""
    n = len(y)
    approved = proba < approve_below
    n_app = int(approved.sum())
    refer = (proba >= approve_below) & (proba <= reject_above)
    return {
        "approve_rate": n_app / n,
        "bad_rate_approved": float(y[approved].mean()) if n_app else None,
        "refer_rate": float(refer.sum()) / n,
    }


def _check(y: Sequence[int], proba: Sequence[float]) -> tuple[np.ndarray, np.ndarray]:
    y_arr, p_arr = np.asarray(y, dtype=np.float64), np.asarray(proba, dtype=np.float64)
    if y_arr.shape != p_arr.shape or y_arr.size == 0:
        raise ValueError("y and proba must be non-empty and the same length")
    if not np.isin(y_arr, (0.0, 1.0)).all():
        raise ValueError("y must hold 0 and 1 only")
    if not np.isfinite(p_arr).all():
        raise ValueError("proba must be finite")
    return y_arr, p_arr


def curve_rows(y: Sequence[int], proba: Sequence[float], model_version: str, *, approve_below: float, reject_above: float,
               band_width: Optional[float] = None, cutoffs: Optional[Sequence[float]] = None) -> list[dict]:
    """One row per candidate cutoff. ``band_width`` defaults to the current policy's (reject_above - approve_below)."""
    y_arr, p_arr = _check(y, proba)
    width = reject_above - approve_below if band_width is None else band_width
    rows = []
    for c in cutoffs if cutoffs is not None else candidate_cutoffs():
        pt = _point(y_arr, p_arr, c, c + width)
        rows.append({"model_version": model_version, "cutoff": float(c), **pt,
                     "is_current_approve_below": int(abs(c - approve_below) < _EPS),
                     "is_current_reject_above": int(abs(c - reject_above) < _EPS)})
    return rows


def widest_band_within(proba: Sequence[float], approve_below: float, max_refer_share: float) -> float:
    """The largest ``reject_above`` for which the review band ``[approve_below, reject_above]`` holds at most the share."""
    p = np.sort(np.asarray(proba, dtype=np.float64))
    above = p[p >= approve_below]
    allowed = int(np.floor(max_refer_share * len(p) + _EPS))
    if allowed <= 0:
        return approve_below
    if allowed >= len(above):
        return float(min(max(p[-1], approve_below), 0.99))
    # the (allowed+1)-th referred score would overflow the capacity: the band must end just below it
    return float(np.nextafter(above[allowed], 0.0))


def recommendation_rows(y: Sequence[int], proba: Sequence[float], model_version: str, *, approve_below: float, reject_above: float,
                        underwriter_capacity_per_day: Optional[float] = None, expected_daily_volume: Optional[float] = None,
                        cutoffs: Optional[Sequence[float]] = None, now: Optional[datetime] = None,
                        policy_version: str = "", policy_signed: bool = False) -> list[dict]:
    """The current policy and the anchors of ch. 12 p. 300, each as a candidate ``(approve_below, reject_above)`` pair.

    The reference is the current policy on this holdout: its approval rate and the bad rate of its approved. The two anchors
    search the candidate grid: keep the approval rate (within a half point) with the lowest bad rate, and keep the bad rate
    (within 0.05 point) with the highest approval rate. Every anchor keeps the current width of the review band, except the
    capacity anchor, which widens it to the most the underwriters can take. Candidates are suggestions; the job never edits a policy."""
    y_arr, p_arr = _check(y, proba)
    grid = curve_rows(y_arr, p_arr, model_version, approve_below=approve_below, reject_above=reject_above, cutoffs=cutoffs)
    width = reject_above - approve_below
    generated = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M:%S")

    def row(anchor: str, a: float, r: float) -> dict:
        return {"model_version": model_version, "anchor": anchor, "approve_below": float(a), "reject_above": float(r),
                **_point(y_arr, p_arr, a, r), "generated_at": generated,
                "policy_version": policy_version, "policy_signed": int(policy_signed)}

    current = row(ANCHOR_CURRENT, approve_below, reject_above)
    out = [current]
    scored = [g for g in grid if g["bad_rate_approved"] is not None]
    same_approval = [g for g in scored if g["approve_rate"] >= current["approve_rate"] - APPROVAL_TOLERANCE]
    if same_approval:
        best = min(same_approval, key=lambda g: (g["bad_rate_approved"], -g["approve_rate"]))
        out.append(row(ANCHOR_KEEP_APPROVAL, best["cutoff"], min(best["cutoff"] + width, 0.99)))
    if current["bad_rate_approved"] is not None:
        same_bad = [g for g in scored if g["bad_rate_approved"] <= current["bad_rate_approved"] + BAD_RATE_TOLERANCE]
        if same_bad:
            best = max(same_bad, key=lambda g: (g["approve_rate"], -g["bad_rate_approved"]))
            out.append(row(ANCHOR_KEEP_BAD_RATE, best["cutoff"], min(best["cutoff"] + width, 0.99)))
    if underwriter_capacity_per_day and expected_daily_volume and expected_daily_volume > 0:
        share = min(float(underwriter_capacity_per_day) / float(expected_daily_volume), 1.0)
        out.append(row(ANCHOR_REVIEW_CAPACITY, approve_below, widest_band_within(p_arr, approve_below, share)))
    return out
