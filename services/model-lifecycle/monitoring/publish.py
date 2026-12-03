"""Turn a monitoring report into the rows of the ``model_monitoring`` BI tables and write them.

Pure functions build the rows (testable without ClickHouse); :func:`publish` writes them with a writer that has an
``insert(table, rows)`` method. Only aggregates are published: no application id, no raw input values.
"""

from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Any, Mapping, Optional, Protocol, Sequence

from validation import stability


class Writer(Protocol):
    def insert(self, table: str, rows: Sequence[Mapping[str, Any]]) -> int: ...


def report_date(report: Mapping[str, Any]) -> str:
    window = report.get("window")
    stamp = (window or {}).get("to") or report["generated_at"]
    moment = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).date().isoformat()


def range_labels(edges: Sequence[float]) -> list[str]:
    """``score_range`` of each bin of right-closed edges: ``<= e1``, ``e1 - e2``, ..., ``> en`` (P(default))."""
    labels = []
    for index in range(len(edges) + 1):
        if index == 0:
            labels.append(f"<= {edges[0]:.3f}" if edges else "all")
        elif index == len(edges):
            labels.append(f"> {edges[-1]:.3f}")
        else:
            labels.append(f"{edges[index - 1]:.3f} - {edges[index]:.3f}")
    return labels


def _finite(value: Any) -> Optional[float]:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def stability_bin_rows(report: Mapping[str, Any], score_spec: Mapping[str, Any]) -> list[dict]:
    section = report["score_psi"]
    if "actual_share" not in section:
        return []
    labels = range_labels(score_spec["edges"])
    rows = []
    for order, (expected, actual) in enumerate(zip(section["expected_share"], section["actual_share"]), start=1):
        e, a = max(expected, stability.EPSILON), max(actual, stability.EPSILON)
        rows.append({
            "report_date": report_date(report), "model_version": report["model_version"], "bin_order": order,
            "score_range": labels[order - 1], "expected_pct": 100.0 * expected, "actual_pct": 100.0 * actual,
            "index_value": (a - e) * math.log(a / e),
        })
    return rows


def summary_row(report: Mapping[str, Any]) -> dict:
    shadow, csi, overrides = report["shadow"], report["csi"], report.get("overrides", {})
    direction = overrides.get("by_direction", {})
    versions = shadow.get("versions") or []
    coverage = report.get("coverage") or {}
    share = coverage.get("segment_share") or {}
    return {
        "report_date": report_date(report),
        "model_version": report["model_version"],
        "events": int(report["decisions"]["events"]),
        "score_psi": _finite(report["score_psi"].get("psi")),
        "shadow_version": versions[0] if versions else None,
        "shadow_psi": _finite(shadow.get("psi")),
        "band_agreement": _finite(shadow.get("band_agreement_rate")),
        "input_missing_rate": _finite(csi.get("mean_missing_rate")),
        # Real overrides (ADR-0025): a human final disposition opposite to an automated reject (low side) or approve (high side).
        "low_side_overrides": int(overrides.get("overrides", {}).get("low_side", 0)),
        "high_side_overrides": int(overrides.get("overrides", {}).get("high_side", 0)),
        # Reviewed referrals (no automated approve or reject existed, so these are not overrides), by human outcome.
        "referrals_approved": int(direction.get("toward_approval", 0)),
        "referrals_rejected": int(direction.get("toward_rejection", 0)),
        "reviewed": int(overrides.get("attributed", 0)),
        # File rules (ADR-0024): score PSI and CSI cover only eligible events (full coverage or a thick bureau file).
        "eligible_share": _finite(coverage.get("eligible_share")),
        "mean_feature_coverage": _finite(coverage.get("mean_feature_coverage")),
        "segment_thick_share": _finite(share.get("thick")),
        "segment_thin_share": _finite(share.get("thin")),
        "segment_no_hit_share": _finite(share.get("no_hit")),
    }


def feature_rows(report: Mapping[str, Any]) -> list[dict]:
    return [
        {"report_date": report_date(report), "model_version": report["model_version"], "feature": r["feature"],
         "csi": r["csi"], "missing_rate": r["missing_rate"], "dev_missing_rate": r["expected_missing_rate"]}
        for r in report["csi"].get("ranked", [])
    ]


def publish(report: Mapping[str, Any], score_spec: Mapping[str, Any], writer: Writer) -> dict[str, int]:
    """Write the four daily tables. A report without enough data still publishes its summary row."""
    written = {
        "model_monitoring_summary_daily": writer.insert("model_monitoring_summary_daily", [summary_row(report)]),
        "model_stability_bins_daily": writer.insert("model_stability_bins_daily", stability_bin_rows(report, score_spec)),
        "model_feature_stability_daily": writer.insert("model_feature_stability_daily", feature_rows(report)),
    }
    return written
