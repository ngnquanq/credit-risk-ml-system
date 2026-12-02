"""Prometheus text exposition of a monitoring report (gauges, one sample per series)."""

from __future__ import annotations

from typing import Any, Mapping

_STATUS_CODE = {"stable": 0, "investigate": 1, "shift": 2}


def _label(value: Any) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def render(report: Mapping[str, Any]) -> str:
    version = _label(report["model_version"])
    lines: "list[str]" = []

    def gauge(name: str, help_text: str, samples: "list[tuple[dict, Any]]") -> None:
        samples = [(labels, v) for labels, v in samples if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if not samples:
            return
        lines.append(f"# HELP {name} {help_text}")
        lines.append(f"# TYPE {name} gauge")
        for labels, value in samples:
            body = ",".join(f'{k}="{_label(v)}"' for k, v in {"model_version": version, **labels}.items())
            lines.append(f"{name}{{{body}}} {float(value):.10g}")

    decisions = report["decisions"]
    gauge("model_monitoring_events", "Decision events in the window for the monitored version.", [({}, decisions["events"])])
    for key in ("approval_rate", "reject_rate", "manual_review_rate", "unavailable_rate", "mean_probability"):
        gauge(f"model_monitoring_{key}", f"{key.replace('_', ' ').capitalize()} over the window.", [({}, decisions[key])])
    score, shadow, csi = report["score_psi"], report["shadow"], report["csi"]
    gauge("model_monitoring_score_psi", "PSI of champion probabilities against the score_bins baseline.", [({}, score.get("psi"))])
    gauge("model_monitoring_score_psi_events", "Scored champion events used to calculate score PSI.", [({}, score.get("n"))])
    gauge("model_monitoring_shadow_psi", "PSI of shadow against champion probabilities.", [({}, shadow.get("psi"))])
    gauge("model_monitoring_shadow_band_agreement", "Share of events where shadow and champion chose the same band.", [({}, shadow.get("band_agreement_rate"))])
    gauge("model_monitoring_csi", "Characteristic stability index per model input.", [({"feature": r["feature"]}, r["csi"]) for r in csi.get("ranked", [])])
    gauge("model_monitoring_missing_rate", "Share of null values per model input in the monitored rows.", [({"feature": r["feature"]}, r["missing_rate"]) for r in csi.get("ranked", [])])
    gauge("model_monitoring_expected_missing_rate", "Baseline null share for each monitored input.",
          [({"feature": r["feature"]}, r.get("expected_missing_rate")) for r in csi.get("ranked", [])])
    quality = report.get("input_quality", {})
    gauge("model_monitoring_input_missing_rate", "Share of missing values per available model input.",
          [({"feature": feature}, result.get("missing_rate")) for feature, result in quality.get("features", {}).items()])
    for metric, field in (("invalid_type_rate", "invalid_type_rate"),
                          ("out_of_range_rate", "out_of_range_rate"),
                          ("unseen_category_rate", "unseen_category_rate")):
        gauge(f"model_monitoring_{metric}", f"Share of non-missing input values failing {metric.replace('_rate', '').replace('_', ' ')} checks.",
              [({"feature": feature}, result.get(field)) for feature, result in quality.get("features", {}).items()
               if metric != "out_of_range_rate" or result.get("range_check_available")])
    overrides = report.get("overrides", {})
    if overrides.get("status") == "available":
        gauge("model_monitoring_overrides", "Reviewed applications attributable to the monitored model version.",
              [({}, overrides.get("attributed"))])
        gauge("model_monitoring_override_unscored", "Reviews for this model version with no valid original score.",
              [({}, overrides.get("unscored"))])
        gauge("model_monitoring_override_unattributable", "Reviews without an original model version.",
              [({}, overrides.get("unattributable"))])
        gauge("model_monitoring_override_direction", "Reviewed outcomes by direction for the monitored model version.",
              [({"direction": direction}, count) for direction, count in overrides.get("by_direction", {}).items()])
    gauge(
        "model_monitoring_status",
        "0 stable, 1 investigate, 2 shift. Absent when there was too little data.",
        [({"kind": kind}, _STATUS_CODE.get(section["status"])) for kind, section in (("score", score), ("csi", csi), ("shadow", shadow),
            ("input_quality", quality), ("overall", {"status": report["overall_status"]}))],
    )
    return "\n".join(lines) + "\n"
