"""Verify training-to-serving parity across Feast online schemas, preprocessing, and ScoringEngine (E2 / ADR-0003 / ADR-0018).

Checks two contracts that ``scripts/parity/bureau_parity.py`` does not cover:
  1. Schema & registry resolution: every feature in the governed feature sets (``v2-no-gender``, ``legacy-v1``) plus
     ``BUREAU_TOTAL_COUNT`` (ADR-0024 segment input) resolves cleanly against ``services/feature-store/feast_repo``'s
     live ``application_features``, ``external_features`` and ``dwh_features`` schemas via ``scoring.features.resolve_columns``.
  2. Golden vector, probability & TreeSHAP parity: for an exported serving bundle (``golden.parquet``, ``preprocess.json``,
     ``xgboost.ubj``, ``feast_metadata.yaml``, ``reason_map.json``), simulating Feast ``get_online_features().to_dict()``
     payloads with Feast's exact per-field wire types (``Float32``, ``Int64``, ``String``, ``None``) through
     ``map_values`` -> ``ScoringEngine`` reproduces ``golden.parquet`` probabilities, TreeSHAP additivity, and ADR-0024
     thin-file / thick-file routing.

Usage:
    python scripts/parity/feast_scoring_parity.py --bundle-dir /path/to/serving_bundle
    python scripts/parity/feast_scoring_parity.py --schema-only
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
from pathlib import Path
import sys
from typing import Any, Mapping, Optional

import numpy as np
import pandas as pd
import xgboost

ROOT = Path(__file__).resolve().parents[2]
for rel in ("contracts", "libs", "services", "services/model-lifecycle", "services/feature-store"):
    candidate = str(ROOT / rel)
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

import preprocessing  # noqa: E402
from training.feature_preprocessing import load_feature_set  # noqa: E402
from scoring.bundles import BundleRejected, BundleStore, load_bundle  # noqa: E402
from scoring.config import ScoringSettings  # noqa: E402
from scoring.engine import ScoringEngine  # noqa: E402
from scoring.features import FeatureSource, map_values, resolve_columns  # noqa: E402
from scoring.policy import build_policy  # noqa: E402
from scoring.registry import ModelRegistry  # noqa: E402
from scoring.routing import RoutingWatcher  # noqa: E402
from scoring.triton import TritonResult  # noqa: E402

DEFAULT_FEAST_REPO = ROOT / "services" / "feature-store" / "feast_repo"
VIEW_SCHEMAS = (
    ("application_features", "application_schema.json"),
    ("external_features", "external_schema.json"),
    ("dwh_features", "dwh_schema.json"),
)


def load_feast_schema_catalog(
    feast_repo_dir: Path = DEFAULT_FEAST_REPO,
) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    """Return ``(available, field_types)`` matching ``FeastFeatureSource.resolve()`` over the repo JSON schemas."""
    schema_dir = feast_repo_dir / "feature_schema"
    available: dict[str, tuple[str, str]] = {}
    field_types: dict[str, str] = {}
    for view_name, filename in VIEW_SCHEMAS:
        entries = json.loads((schema_dir / filename).read_text(encoding="utf-8"))
        for entry in entries:
            name = str(entry["name"])
            dtype = str(entry.get("type", "String"))
            available.setdefault(name.lower(), (view_name, name))
            field_types[f"{view_name}:{name}"] = dtype
    return available, field_types


def check_feature_sets_against_feast(
    feast_repo_dir: Path = DEFAULT_FEAST_REPO,
    versions: tuple[str, ...] = ("v2-no-gender",),
    segment_feature: str = "BUREAU_TOTAL_COUNT",
) -> dict[str, Any]:
    """Verify active governed feature sets and segment counter exist in Feast schemas while protected gender is absent."""
    available, _ = load_feast_schema_catalog(feast_repo_dir)
    checked: dict[str, Any] = {}
    for version in versions:
        fs = load_feature_set(version)
        columns = list(fs.columns)
        metadata = {"feature_mapping": {col.lower(): col for col in columns}}
        refs = resolve_columns(metadata, columns, available)
        checked[version] = {"n_features": len(columns), "resolved_refs": len(refs)}
    if "code_gender" in available:
        raise ValueError("Protected attribute CODE_GENDER must not be exposed in Feast online schemas")
    legacy = load_feature_set("legacy-v1")
    legacy_rejected = False
    try:
        resolve_columns({"feature_mapping": {c.lower(): c for c in legacy.columns}}, list(legacy.columns), available)
    except BundleRejected as exc:
        legacy_rejected = exc.reason == "features_not_in_registry" and "CODE_GENDER" in exc.detail
    if not legacy_rejected:
        raise ValueError("Expected legacy-v1 (with CODE_GENDER) to be rejected by Feast schema resolution")
    seg_present = segment_feature.lower() in available
    if not seg_present:
        raise ValueError(f"Segment feature {segment_feature!r} is missing from Feast schemas")
    return {
        "feature_sets": checked,
        "legacy_gender_rejected": legacy_rejected,
        "segment_feature": segment_feature,
        "available_fields": len(available),
    }


def _coerce_as_feast_wire_value(value: Any, feast_dtype: str) -> Any:
    """Simulate Feast Redis serialization + ``get_online_features().to_dict()`` deserialization."""
    if value is None or (isinstance(value, float) and math.isnan(value)) or pd.isna(value):
        return None
    if feast_dtype == "Float32":
        return float(np.float32(float(value)))
    if feast_dtype == "Int64":
        return int(round(float(value)))
    if feast_dtype == "String":
        return value if isinstance(value, str) else str(value)
    return value


class _DirBundleStore(BundleStore):
    def __init__(self, root: Path):
        self._root = root

    def read(self, version: str, name: str) -> bytes:
        return (self._root / name).read_bytes()


class _SimulatedFeastSource(FeatureSource):
    def __init__(
        self,
        available: Mapping[str, tuple[str, str]],
        field_types: Mapping[str, str],
        rows_by_id: Mapping[str, Mapping[str, Any]],
        segment_feature: str = "BUREAU_TOTAL_COUNT",
    ):
        self._available = dict(available)
        self._field_types = dict(field_types)
        self._rows_by_id = rows_by_id
        self._segment_feature = segment_feature

    def resolve(self, bundle) -> dict[str, str]:
        cols = resolve_columns(bundle.feast_metadata, list(bundle.feature_order), self._available)
        seg = self._available.get(self._segment_feature.lower())
        if seg is not None:
            cols.setdefault(f"{seg[0]}:{seg[1]}", self._segment_feature)
        return cols

    def fetch(self, columns_by_ref: Mapping[str, str], sk_id_curr: str) -> dict[str, Any]:
        raw_row = self._rows_by_id[sk_id_curr]
        feast_dict: dict[str, list[Any]] = {}
        for ref, model_col in columns_by_ref.items():
            dtype = self._field_types.get(ref, "Float32")
            feast_dict[ref] = [_coerce_as_feast_value(raw_row.get(model_col), dtype)]
        return map_values(feast_dict, columns_by_ref)


def _coerce_as_feast_value(value: Any, dtype: str) -> Any:
    return _coerce_as_feast_wire_value(value, dtype)


class _LocalBoosterTriton:
    """Executes the bundle's real ``xgboost.ubj`` booster (probabilities + TreeSHAP) behind ``TritonBackend``."""

    def __init__(self, model_path: Path):
        self._booster = xgboost.Booster()
        self._booster.load_model(model_path)

    def infer(self, version: str, matrix: np.ndarray, timeout_s: float, want_shap: bool = True) -> TritonResult:
        proba = float(self._booster.inplace_predict(matrix)[0])
        shap = None
        if want_shap:
            dmat = xgboost.DMatrix(matrix)
            shap = np.asarray(self._booster.predict(dmat, pred_contribs=True)[0], dtype=np.float64)
        return TritonResult(probability=proba, treeshap=shap)


def verify_bundle_via_feast(
    bundle_dir: str | Path,
    feast_repo_dir: str | Path = DEFAULT_FEAST_REPO,
    *,
    max_rows: int = 200,
    proba_atol: float = 2e-5,
) -> dict[str, Any]:
    """Run golden rows through simulated Feast wire types -> map_values -> ScoringEngine -> XGBoost booster."""
    bdir = Path(bundle_dir)
    frepo = Path(feast_repo_dir)
    available, field_types = load_feast_schema_catalog(frepo)

    manifest_bytes = (bdir / "manifest.json").read_bytes()
    import hashlib

    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    store = _DirBundleStore(bdir)
    probe_bundle = load_bundle(store, "parity", manifest_sha)
    refs = resolve_columns(probe_bundle.feast_metadata, list(probe_bundle.feature_order), available)

    golden = pd.read_parquet(bdir / "golden.parquet")
    if len(golden) > max_rows:
        golden = golden.iloc[:max_rows].copy()
    golden = golden.reset_index(drop=True)

    order = list(probe_bundle.feature_order)
    rows_by_id: dict[str, dict[str, Any]] = {}
    for idx, row in golden.iterrows():
        payload = {col: row[col] for col in order}
        payload["BUREAU_TOTAL_COUNT"] = 5  # thick file so ScoringEngine scores rather than referring thin_file
        rows_by_id[str(100_000 + idx)] = payload
    # Add one explicit thin-file probe to verify ADR-0024 referral through Feast's segment feature
    thin_id = "thin-probe"
    rows_by_id[thin_id] = {**{col: golden.iloc[0][col] for col in order}, "BUREAU_TOTAL_COUNT": 0}

    feast_source = _SimulatedFeastSource(available, field_types, rows_by_id)
    import tempfile

    with tempfile.TemporaryDirectory() as tmp_routing_dir:
        routing_path = Path(tmp_routing_dir) / "routing.json"
        routing_path.write_text(
            json.dumps({
                "model": "credit_risk",
                "champion": "parity",
                "challenger": None,
                "previous": None,
                "updated_at": "2026-12-04T00:00:00Z",
                "manifests": {"parity": manifest_sha},
            }),
            encoding="utf-8",
        )
        settings = ScoringSettings(routing_path=str(routing_path), explain_enabled=True, bundle_retry_seconds=0.0)
        registry = ModelRegistry(RoutingWatcher(routing_path), store, feast_source, retry_seconds=0.0)
        registry.refresh()
        triton = _LocalBoosterTriton(bdir / "xgboost.ubj")
        engine = ScoringEngine(
            settings=settings,
            policy=build_policy(settings),
            registry=registry,
            triton=triton,
            features=feast_source,
        )

        max_proba_diff = 0.0
        max_matrix_diff = 0.0
        non_additive = 0

        async def _run_all() -> dict[str, Any]:
            nonlocal max_proba_diff, max_matrix_diff, non_additive
            for idx in range(len(golden)):
                sk_id = str(100_000 + idx)
                fetched = feast_source.fetch(refs, sk_id)
                matrix = preprocessing.transform(
                    probe_bundle.params, pd.DataFrame([{c: fetched.get(c) for c in order}], columns=order)
                )
                stored_matrix = golden.loc[idx, [f"x__{c}" for c in order]].to_numpy(dtype=np.float32)
                finite = ~(np.isnan(matrix[0]) & np.isnan(stored_matrix))
                if np.any(finite):
                    mat_diff = float(np.max(np.abs(matrix[0][finite] - stored_matrix[finite])))
                    max_matrix_diff = max(max_matrix_diff, mat_diff)

                event, _ = await engine.decide_by_id(sk_id, event_id=f"parity-{idx}")
                expected_p = float(golden.loc[idx, "proba"])
                actual_p = float(event["probability"])
                max_proba_diff = max(max_proba_diff, abs(actual_p - expected_p))
                if not event.get("explanation", {}).get("additive_ok", False):
                    non_additive += 1

            thin_event, _ = await engine.decide_by_id(thin_id, event_id="parity-thin")
            return thin_event

        thin_event = asyncio.run(_run_all())
    parity_ok = (
        max_proba_diff <= proba_atol
        and non_additive == 0
        and thin_event["status"] == "manual_review"
        and thin_event["reasons"] == ["thin_file"]
        and thin_event["bureau_segment"] == "no_hit"
    )
    result = {
        "rows_checked": len(golden),
        "resolved_features": len(refs),
        "max_matrix_abs_diff": max_matrix_diff,
        "max_proba_abs_diff": max_proba_diff,
        "proba_tolerance": proba_atol,
        "shap_non_additive_rows": non_additive,
        "thin_file_referral_verified": thin_event["reasons"] == ["thin_file"],
        "parity_ok": parity_ok,
    }
    if not parity_ok:
        raise RuntimeError(f"Feast-to-scoring parity check failed: {result}")
    return result


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Verify Feast -> Scoring feature & golden bundle parity.")
    ap.add_argument("--bundle-dir", help="Directory containing an exported serving bundle")
    ap.add_argument("--feast-repo", default=str(DEFAULT_FEAST_REPO))
    ap.add_argument("--schema-only", action="store_true", help="Check feature-set schema resolution only")
    ap.add_argument("--max-rows", type=int, default=200)
    args = ap.parse_args(argv)

    schema_summary = check_feature_sets_against_feast(Path(args.feast_repo))
    if args.schema_only or not args.bundle_dir:
        print(json.dumps(schema_summary, sort_keys=True))
        return 0 if args.schema_only else 2

    bundle_summary = verify_bundle_via_feast(args.bundle_dir, args.feast_repo, max_rows=args.max_rows)
    print(json.dumps({"schemas": schema_summary, "bundle": bundle_summary}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
