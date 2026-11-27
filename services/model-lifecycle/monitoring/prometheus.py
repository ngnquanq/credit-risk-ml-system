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
    gauge("model_monitoring_shadow_psi", "PSI of shadow against champion probabilities.", [({}, shadow.get("psi"))])
    gauge("model_monitoring_shadow_band_agreement", "Share of events where shadow and champion chose the same band.", [({}, shadow.get("band_agreement_rate"))])
    gauge("model_monitoring_csi", "Characteristic stability index per model input.", [({"feature": r["feature"]}, r["csi"]) for r in csi.get("ranked", [])])
    gauge("model_monitoring_missing_rate", "Share of null values per model input in the monitored rows.", [({"feature": r["feature"]}, r["missing_rate"]) for r in csi.get("ranked", [])])
    gauge(
        "model_monitoring_status",
        "0 stable, 1 investigate, 2 shift. Absent when there was too little data.",
        [({"kind": kind}, _STATUS_CODE.get(section["status"])) for kind, section in (("score", score), ("csi", csi), ("shadow", shadow), ("overall", {"status": report["overall_status"]}))],
    )
    return "\n".join(lines) + "\n"
