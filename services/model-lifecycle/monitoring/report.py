"""Monitoring report for one batch of decision events against the routed version's baseline bins.

Definitions
  champion events   events whose ``model_version`` equals the version being monitored (others are counted, not scored)
  scored            champion events that carry a probability
  unavailable       champion events without a probability (no score produced; routed to manual review)
  approval rate     band APPROVE / champion events;  reject rate: band REJECT;  manual review rate: status manual_review
                    or band UNDER_REVIEW (includes unavailable, which is also reported alone)
  score PSI         scored probabilities against ``score_bins.expected_share`` (stability.psi, thresholds 0.10 / 0.25)
  CSI               per model input, raw values of the scored applications against ``feature_bins``
  shadow PSI        shadow probabilities against champion probabilities on the same events, binned with the champion's
                    score_bins edges
  missing rate      share of null cells per input, from the same rows as CSI
  eligible          champion events whose file the model was built for: full input coverage, or a thick bureau file
                    (events from before these fields existed count as eligible). Score PSI and CSI use eligible events
                    only: a thin or incomplete file is routed to review without a score, and a mix shift toward such
                    files would otherwise read as model drift. The coverage section reports the eligible share, the mean
                    coverage and the bureau segment mix beside them.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import math
from typing import Any, Mapping, Optional, Sequence

import pandas as pd

from monitoring.events import DecisionEvent
from monitoring.inputs import InputReader
from validation import bins, stability

SCHEMA_VERSION = 1
MIN_EVENTS = 100
_RANK = {stability.STABLE: 0, stability.INVESTIGATE: 1, stability.SHIFT: 2}
INSUFFICIENT = "insufficient_data"
QUALITY_ALERT_RATE = 0.01


def _rate(count: int, total: int) -> Optional[float]:
    return count / total if total else None


def _worst(statuses: Sequence[str]) -> str:
    known = [s for s in statuses if s in _RANK]
    return max(known, key=_RANK.__getitem__) if known else INSUFFICIENT


def _decision_mix(champion: Sequence[DecisionEvent]) -> dict:
    total = len(champion)
    scored = [e.probability for e in champion if e.probability is not None]
    return {
        "events": total,
        "scored": len(scored),
        "approval_rate": _rate(sum(e.band == "APPROVE" for e in champion), total),
        "reject_rate": _rate(sum(e.band == "REJECT" for e in champion), total),
        "manual_review_rate": _rate(sum(e.status == "manual_review" or e.band == "UNDER_REVIEW" for e in champion), total),
        "unavailable_rate": _rate(total - len(scored), total),
        "mean_probability": (sum(scored) / len(scored)) if scored else None,
        "unavailable_reasons": dict(Counter(r for e in champion if e.probability is None for r in e.reasons)),
    }


def eligible(event: DecisionEvent) -> bool:
    """Full input coverage or a thick bureau file; an event with neither field is from before the file rules."""
    if event.bureau_segment is None and event.feature_coverage is None:
        return True
    return event.bureau_segment == "thick" or (event.feature_coverage is not None and event.feature_coverage >= 1.0)


def _coverage_section(champion: Sequence[DecisionEvent]) -> dict:
    total = len(champion)
    coverages = [e.feature_coverage for e in champion if e.feature_coverage is not None]
    mix = Counter(e.bureau_segment for e in champion if e.bureau_segment is not None)
    known = sum(mix.values())
    return {
        "events": total,
        "eligible": sum(eligible(e) for e in champion),
        "eligible_share": _rate(sum(eligible(e) for e in champion), total),
        "mean_feature_coverage": (sum(coverages) / len(coverages)) if coverages else None,
        "segments": dict(mix),
        "segment_known_events": known,
        "segment_share": {name: _rate(mix.get(name, 0), known) for name in ("thick", "thin", "no_hit")} if known else {},
    }


def _score_section(score_spec: Mapping[str, Any], champion: Sequence[DecisionEvent], min_events: int) -> dict:
    probabilities = [e.probability for e in champion if e.probability is not None]
    if len(probabilities) < min_events:
        return {"status": INSUFFICIENT, "n": len(probabilities), "min_events": min_events}
    actual = bins.score_shares(score_spec, probabilities)
    value = stability.psi(score_spec["expected_share"], actual)
    return {
        "psi": value,
        "status": stability.status(value),
        "n": len(probabilities),
        "expected_share": list(score_spec["expected_share"]),
        "actual_share": actual,
    }


def _shadow_section(score_spec: Mapping[str, Any], champion: Sequence[DecisionEvent], min_events: int) -> dict:
    with_shadow = [e for e in champion if e.shadow is not None]
    # Shadow PSI and band agreement use one population, the same as mart_challenger_agreement_daily: events where the
    # champion actually scored and the shadow scored without error. A referral the champion did not score (thin_file,
    # features_incomplete; ADR-0024) carries a rule band, not a score band, so comparing it with the shadow's band would
    # read as disagreement that is not one.
    scored = [e for e in with_shadow
              if e.probability is not None and e.shadow.probability is not None and e.shadow.error is None]
    pairs = [(e.probability, e.shadow.probability) for e in scored]
    section: dict = {
        "events": len(with_shadow),
        "compared": len(pairs),
        "versions": sorted({e.shadow.version for e in with_shadow if e.shadow.version}),
        "error_rate": _rate(sum(e.shadow.error is not None for e in with_shadow), len(with_shadow)),
    }
    if not with_shadow:
        return {**section, "status": "no_shadow"}
    if len(pairs) < min_events:
        return {**section, "status": INSUFFICIENT, "min_events": min_events}
    expected = bins.score_shares(score_spec, [p[0] for p in pairs])
    actual = bins.score_shares(score_spec, [p[1] for p in pairs])
    value = stability.psi(expected, actual)
    both_band = [(e.band, e.shadow.band) for e in scored if e.shadow.band is not None]
    bands_order = ("APPROVE", "UNDER_REVIEW", "REJECT")
    swap_set = {
        cb: {sb: sum(a == cb and b == sb for a, b in both_band) for sb in bands_order}
        for cb in bands_order
    }
    reject_to_approve = swap_set["REJECT"]["APPROVE"]
    approve_to_reject = swap_set["APPROVE"]["REJECT"]
    return {
        **section,
        "psi": value,
        "status": stability.status(value),
        "mean_abs_difference": sum(abs(a - b) for a, b in pairs) / len(pairs),
        "band_agreement_rate": _rate(sum(a == b for a, b in both_band), len(both_band)),
        "swap_set": swap_set,
        "reject_to_approve": reject_to_approve,
        "reject_to_approve_rate": _rate(reject_to_approve, len(both_band)),
        "approve_to_reject": approve_to_reject,
        "approve_to_reject_rate": _rate(approve_to_reject, len(both_band)),
    }


def _expected_missing(spec: Mapping[str, Any]) -> float:
    if spec["type"] == "numeric":
        return float(spec["expected_share"][-1])  # shares are [numeric bins..., missing]
    if bins.MISSING in spec["categories"]:
        return float(spec["expected_share"][spec["categories"].index(bins.MISSING)])
    return 0.0


def _csi_section(
    feature_spec: Mapping[str, Any],
    frame: Optional[pd.DataFrame],
    min_events: int,
) -> dict:
    features: Mapping[str, Any] = feature_spec["features"]
    if frame is None:
        return {"status": "no_reader", "unavailable_features": sorted(features)}
    if len(frame) < min_events:
        return {
            "status": INSUFFICIENT,
            "rows": int(len(frame)),
            "min_events": min_events,
            "unavailable_features": sorted(set(features) - set(frame.columns)),
        }
    ranked = []
    for name, spec in features.items():
        if name not in frame.columns:
            continue
        value = stability.psi(spec["expected_share"], bins.actual_shares(spec, frame[name]))
        ranked.append(
            {
                "feature": name,
                "csi": value,
                "status": stability.status(value),
                "missing_rate": float(frame[name].isna().mean()),
                "expected_missing_rate": _expected_missing(spec),
            }
        )
    ranked.sort(key=lambda row: row["csi"], reverse=True)
    return {
        "status": _worst([r["status"] for r in ranked]),
        "rows": int(len(frame)),
        "ranked": ranked,
        "unavailable_features": sorted(set(features) - set(frame.columns)),
        "mean_missing_rate": (sum(r["missing_rate"] for r in ranked) / len(ranked)) if ranked else None,
    }


def _csi_from_codes(feature_spec: Mapping[str, Any], coded: Sequence[DecisionEvent], min_events: int) -> dict:
    """CSI from the bin each input fell in at decision time (written by scoring), counted per bin.

    Not read from the warehouse, so applicants the warehouse does not hold are covered, and a restated feature cannot
    change a past decision's bin. Counts are over eligible scored decisions of this model version.
    """
    features: Mapping[str, Any] = feature_spec["features"]
    if len(coded) < min_events:
        return {"status": INSUFFICIENT, "rows": len(coded), "min_events": min_events, "source": "decision_bin_codes",
                "unavailable_features": []}
    ranked = []
    for name, spec in features.items():
        size = len(spec["expected_share"])
        counts = [0] * size
        for event in coded:
            code = event.feature_bin_codes.get(name)
            if code is not None and code < size:
                counts[code] += 1
        total = sum(counts)
        if not total:
            continue
        value = stability.psi(spec["expected_share"], [c / total for c in counts])
        ranked.append({
            "feature": name, "csi": value, "status": stability.status(value),
            "missing_rate": counts[-1] / total if spec["type"] == "numeric"
            else (counts[spec["categories"].index(bins.MISSING)] / total if bins.MISSING in spec["categories"] else 0.0),
            "expected_missing_rate": _expected_missing(spec),
        })
    ranked.sort(key=lambda row: row["csi"], reverse=True)
    return {
        "status": _worst([r["status"] for r in ranked]) if ranked else INSUFFICIENT,
        "rows": len(coded), "source": "decision_bin_codes", "ranked": ranked,
        "unavailable_features": sorted(set(features) - {r["feature"] for r in ranked}),
        "mean_missing_rate": (sum(r["missing_rate"] for r in ranked) / len(ranked)) if ranked else None,
    }


def _input_quality_section(feature_spec: Mapping[str, Any], frame: Optional[pd.DataFrame]) -> dict:
    """Check model inputs against training-time types, extrema, categories and nulls.

    Only explicit training extrema are used as numeric bounds. Older bundles carry
    quantile edges only, which are deliberately not treated as valid-range limits.
    """
    if frame is None:
        return {"status": "no_reader", "features": {}}
    rows = int(len(frame))
    results: dict[str, dict] = {}
    findings = False
    for name, spec in feature_spec["features"].items():
        if name not in frame.columns:
            results[name] = {"status": "unavailable", "rows": rows}
            continue
        values = frame[name]
        missing = values.isna()
        entry: dict[str, Any] = {
            "rows": rows,
            "missing": int(missing.sum()),
            "missing_rate": float(missing.mean()) if rows else None,
        }
        if spec["type"] == "numeric":
            numeric = pd.to_numeric(values, errors="coerce")
            finite = numeric.notna() & numeric.map(lambda value: math.isfinite(float(value)) if pd.notna(value) else False)
            invalid = ~missing & ~finite
            entry["invalid_type"] = int(invalid.sum())
            minimum, maximum = spec.get("minimum"), spec.get("maximum")
            if minimum is not None and maximum is not None:
                out_of_range = finite & ((numeric < minimum) | (numeric > maximum))
                entry.update({"range_check_available": True, "out_of_range": int(out_of_range.sum()),
                              "minimum": float(minimum), "maximum": float(maximum)})
            else:
                entry.update({"range_check_available": False, "out_of_range": 0})
            denominator = max(rows - entry["missing"], 1)
            entry["invalid_type_rate"] = entry["invalid_type"] / denominator
            entry["out_of_range_rate"] = entry["out_of_range"] / denominator
            bad = max(entry["invalid_type_rate"], entry["out_of_range_rate"]) >= QUALITY_ALERT_RATE
        else:
            categories = set(spec["categories"])
            def category_key(value: Any) -> str:
                if isinstance(value, str):
                    return value
                if isinstance(value, (int, float)):
                    return repr(float(value))
                return str(value)
            unseen = (~missing) & ~values.map(lambda value: category_key(value) in categories if pd.notna(value) else True)
            entry["unseen_category"] = int(unseen.sum())
            denominator = max(rows - entry["missing"], 1)
            entry["unseen_category_rate"] = entry["unseen_category"] / denominator
            bad = entry["unseen_category_rate"] >= QUALITY_ALERT_RATE
        entry["status"] = "investigate" if bad else "stable"
        findings |= bad
        results[name] = entry
    available = [entry for entry in results.values() if entry["status"] != "unavailable"]
    status = "investigate" if findings else ("stable" if rows > 0 and available else INSUFFICIENT)
    return {"status": status, "rows": rows, "features": results}


def _override_section(rows: Optional[Sequence[Mapping[str, Any]]], model_version: str,
                      auto_rejected: int = 0, auto_approved: int = 0) -> dict:
    """Aggregate review outcomes against the immutable first automated score row.

    The reader returns only review outcome and original automated-model fields; no
    application identifiers or reviewer identifiers are included in this report.
    """
    if rows is None:
        return {"status": "no_reader", "events": 0, "attributed": 0, "unscored": 0, "unattributable": 0,
                "other_versions": {}, "by_direction": {"toward_approval": 0, "toward_rejection": 0},
                "overrides": {"low_side": 0, "high_side": 0, "low_side_rate": None, "high_side_rate": None}}
    # "by_direction", "attributed" and the other referral keys describe reviews of REFERRALS (no automated approve or
    # reject existed, so nothing was overridden); "overrides" counts the real ones (ADR-0025) against the automated
    # rejections and approvals of this version, so the rates are Siddiqi's override rates.
    real = [row for row in rows if row.get("kind") == "override"]
    rows = [row for row in rows if row.get("kind") != "override"]
    version_rows = [row for row in rows if row.get("model_version") == model_version]
    attributable = [row for row in version_rows if row.get("score") is not None]
    directions = {
        "toward_approval": sum(row.get("outcome") == "approved" for row in attributable),
        "toward_rejection": sum(row.get("outcome") == "rejected" for row in attributable),
    }
    # Reviews without a matching model version cannot be assigned to this version;
    # matching-version reviews without a valid original score are reported separately.
    unscored = sum(row.get("score") is None for row in version_rows)
    unattributable = sum(not row.get("model_version") for row in rows)
    other_versions = Counter(str(row["model_version"]) for row in rows
                             if row.get("model_version") and row.get("model_version") != model_version)
    mine = [row for row in real if row.get("model_version") == model_version]
    low = sum(row.get("outcome") == "approved" for row in mine)  # approved after an automated rejection
    high = sum(row.get("outcome") == "rejected" for row in mine)  # rejected after an automated approval
    return {"status": "available", "events": len(version_rows), "attributed": len(attributable),
            "unscored": unscored, "unattributable": unattributable, "other_versions": dict(other_versions),
            "by_direction": directions,
            "automated_rejected": auto_rejected, "automated_approved": auto_approved,
            "overrides": {"low_side": low, "high_side": high,
                          "low_side_rate": _rate(low, auto_rejected), "high_side_rate": _rate(high, auto_approved)},
            "direction_rate": {key: _rate(value, len(attributable)) for key, value in directions.items()}}


def _json_safe(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def build_report(
    events: Sequence[DecisionEvent],
    *,
    model_version: str,
    score_spec: Mapping[str, Any],
    feature_spec: Optional[Mapping[str, Any]],
    reader: Optional[InputReader] = None,
    window: Optional["tuple[datetime, datetime]"] = None,
    duplicates_dropped: int = 0,
    min_events: int = MIN_EVENTS,
    now: Optional[datetime] = None,
    override_rows: Optional[Sequence[Mapping[str, Any]]] = None,
) -> dict:
    champion = [e for e in events if e.model_version == model_version]
    others = Counter(e.model_version or "none" for e in events if e.model_version != model_version)
    in_scope = [e for e in champion if eligible(e)]
    score = _score_section(score_spec, in_scope, min_events)
    shadow = _shadow_section(score_spec, champion, min_events)
    frame: Optional[pd.DataFrame] = None
    if feature_spec and reader is not None:
        features = feature_spec["features"]
        ids = sorted({e.sk_id_curr for e in in_scope if e.probability is not None and e.sk_id_curr})
        frame = reader.read(ids, list(features)) if ids else pd.DataFrame()
    coded = [e for e in in_scope if e.probability is not None and e.feature_bin_codes]
    if feature_spec and len(coded) >= min_events:
        csi = _csi_from_codes(feature_spec, coded, min_events)  # decision-time evidence beats a later warehouse lookup
    else:
        csi = _csi_section(feature_spec, frame, min_events) if feature_spec else {"status": "no_baseline"}
    input_quality = _input_quality_section(feature_spec, frame) if feature_spec else {"status": "no_baseline", "features": {}}
    overrides = _override_section(override_rows, model_version,
                                  sum(e.status == "rejected" for e in champion), sum(e.status == "approved" for e in champion))
    return _json_safe(
        {
            "schema_version": SCHEMA_VERSION,
            "generated_at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "model_version": model_version,
            "window": {"from": window[0].isoformat(), "to": window[1].isoformat()} if window else None,
            "events": {
                "total": len(events),
                "champion": len(champion),
                "other_versions": dict(others),
                "duplicates_dropped": duplicates_dropped,
            },
            "decisions": _decision_mix(champion),
            "coverage": _coverage_section(champion),
            "score_psi": score,
            "shadow": shadow,
            "csi": csi,
            "input_quality": input_quality,
            "overrides": overrides,
            "psi_thresholds": {
                "stable_below": stability.STABLE_BELOW,
                "shift_above": stability.SHIFT_ABOVE,
                "epsilon": stability.EPSILON,
            },
            "overall_status": _worst([score["status"], csi["status"], shadow["status"],
                                       input_quality["status"] if input_quality["status"] in _RANK else INSUFFICIENT]),
        }
    )
