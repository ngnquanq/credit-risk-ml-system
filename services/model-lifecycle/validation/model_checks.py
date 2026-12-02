"""Model-behaviour checks for the promotion gate: directional (monotonicity) probes and per-slice discrimination.

Both run at training time on the holdout, because they need the model. The result is a JSON document logged as the run
artifact ``validation/model_checks.json`` plus ``val_checks_*`` metrics and the tag ``validation.model_checks``
(``passed`` or ``failed``) that ``validation.gate.champion_ready`` reads. The rules live in ``model_checks.json`` with a
reason per feature.

Probe design: a fixed random sample of holdout rows (seeded) is scored before and after moving one input in the
risk-reducing direction. A feature fails when the mean PD change exceeds ``max_mean_increase`` or when more than
``max_breach_share`` of the probes rise by more than ``per_probe_tolerance``. Tree models are not strictly monotone, so
an individual rise is tolerated and a systematic one is not. Only the named column moves; columns derived from it in the
mart are not recomputed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

import numpy as np
import pandas as pd

from validation import metrics

CONFIG_PATH = Path(__file__).with_name("model_checks.json")
TAG = "validation.model_checks"


def load_config(path: Optional[Path] = None) -> dict[str, Any]:
    return json.loads((path or CONFIG_PATH).read_text(encoding="utf-8"))


def _shifted(values: pd.Series, spec: Mapping[str, Any], bounds: Mapping[str, Any]) -> pd.Series:
    if spec["op"] == "mul":
        out = values * float(spec["value"])
    elif spec["op"] == "add":
        out = values + float(spec["value"])
    else:
        raise ValueError(f"unknown shift op {spec['op']!r}")
    return out.clip(lower=bounds.get("min"), upper=bounds.get("max"))


def monotonicity(
    predict: Callable[[pd.DataFrame], Sequence[float]], X: pd.DataFrame, config: Mapping[str, Any]
) -> dict[str, Any]:
    cfg = config["monotonicity"]
    probes = X.sample(n=min(int(cfg["probe_size"]), len(X)), random_state=int(cfg["seed"]))
    base = np.asarray(predict(probes), dtype=float)
    results = []
    for rule in cfg["features"]:
        name = rule["feature"]
        if name not in probes.columns:
            results.append({"feature": name, "status": "skipped", "detail": "column not in the model inputs"})
            continue
        col = pd.to_numeric(probes[name], errors="coerce")
        where = rule.get("probe_where", {})
        mask = col.notna()
        if "min" in where:
            mask &= col >= where["min"]
        if "max" in where:
            mask &= col <= where["max"]
        if int(mask.sum()) == 0:
            results.append({"feature": name, "status": "skipped", "detail": "no probe satisfies probe_where"})
            continue
        moved = probes.copy()
        moved[name] = _shifted(col, rule["shift"], rule.get("bounds", {})).where(mask, probes[name])
        delta = (np.asarray(predict(moved), dtype=float) - base)[mask.to_numpy()]
        mean_increase = float(delta.mean())
        breach_share = float((delta > float(cfg["per_probe_tolerance"])).mean())
        passed = mean_increase <= float(cfg["max_mean_increase"]) and breach_share <= float(cfg["max_breach_share"])
        results.append({
            "feature": name, "status": "passed" if passed else "failed", "probes": int(mask.sum()),
            "mean_pd_change": round(mean_increase, 6), "breach_share": round(breach_share, 4),
            "shift": rule["shift"], "reason": rule["reason"],
        })
    return {
        "passed": all(r["status"] != "failed" for r in results),
        "thresholds": {k: cfg[k] for k in ("per_probe_tolerance", "max_mean_increase", "max_breach_share")},
        "features": results,
    }


def _slices(X: pd.DataFrame, cfg: Mapping[str, Any]) -> list[tuple[str, str, np.ndarray]]:
    out: list[tuple[str, str, np.ndarray]] = []
    channel = cfg.get("channel_column")
    if channel and channel in X.columns:
        for value, idx in X.groupby(X[channel].astype("object").fillna("missing")).indices.items():
            mask = np.zeros(len(X), dtype=bool)
            mask[idx] = True
            out.append(("channel", str(value), mask))
    income = cfg.get("income_column")
    if income and income in X.columns:
        col = pd.to_numeric(X[income], errors="coerce")
        n = int(cfg["income_bands"])
        try:
            band = pd.qcut(col, q=n, labels=[f"income_band_{i + 1}_of_{n}" for i in range(n)], duplicates="drop")
        except ValueError:
            band = None
        if band is not None:
            for label in band.cat.categories:
                out.append(("income_band", str(label), (band == label).to_numpy()))
    bureau = cfg.get("bureau_column")
    if bureau and bureau in X.columns:
        has = X[bureau].notna().to_numpy()
        out.append(("bureau_segment", "has_bureau_rows", has))
        out.append(("bureau_segment", "no_bureau_rows", ~has))
    return out


def slice_discrimination(
    y: Sequence[int], proba: Sequence[float], X: pd.DataFrame, config: Mapping[str, Any]
) -> dict[str, Any]:
    cfg = config["slices"]
    y_arr, p_arr = np.asarray(y), np.asarray(proba, dtype=float)
    results = []
    for kind, label, mask in _slices(X.reset_index(drop=True), cfg):
        n, bads = int(mask.sum()), int(y_arr[mask].sum())
        row: dict[str, Any] = {"slice": kind, "value": label, "n": n, "bads": bads}
        if n < int(cfg["min_slice_size"]) or bads < int(cfg["min_slice_bads"]) or bads == n:
            row["status"] = "not_judged"
            row["detail"] = "below the minimum slice size or bad count"
        else:
            auc, ks = metrics.auc(y_arr[mask], p_arr[mask]), metrics.ks(y_arr[mask], p_arr[mask])
            row.update(auc=round(auc, 4), ks=round(ks, 4), status="passed" if auc >= float(cfg["min_auc"]) else "failed")
        results.append(row)
    return {
        "passed": all(r["status"] != "failed" for r in results),
        "thresholds": {k: cfg[k] for k in ("min_auc", "min_slice_size", "min_slice_bads")},
        "slices": results,
    }


def run(
    predict: Callable[[pd.DataFrame], Sequence[float]],
    X: pd.DataFrame,
    y: Sequence[int],
    proba: Sequence[float],
    config: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    cfg = config or load_config()
    mono = monotonicity(predict, X, cfg)
    sl = slice_discrimination(y, proba, X, cfg)
    return {"schema_version": 1, "passed": mono["passed"] and sl["passed"], "monotonicity": mono, "slices": sl}


def failures(result: Mapping[str, Any]) -> list[str]:
    out = [
        f"monotonicity:{r['feature']} mean PD change {r['mean_pd_change']:+.4f}, breach share {r['breach_share']:.2f}"
        for r in result["monotonicity"]["features"] if r["status"] == "failed"
    ]
    out += [
        f"slice:{r['slice']}={r['value']} AUC {r['auc']:.3f} < {result['slices']['thresholds']['min_auc']}"
        for r in result["slices"]["slices"] if r["status"] == "failed"
    ]
    return out


def mlflow_metrics(result: Mapping[str, Any]) -> dict[str, float]:
    return {
        "val_checks_passed": 1.0 if result["passed"] else 0.0,
        "val_checks_monotonicity_failed": float(sum(r["status"] == "failed" for r in result["monotonicity"]["features"])),
        "val_checks_slices_failed": float(sum(r["status"] == "failed" for r in result["slices"]["slices"])),
    }


def log_to_mlflow(mlflow: Any, result: Mapping[str, Any], artifact_path: str = "validation") -> None:
    mlflow.log_dict(dict(result), f"{artifact_path}/model_checks.json")
    mlflow.log_metrics(mlflow_metrics(result))
    mlflow.set_tags({TAG: "passed" if result["passed"] else "failed"})
