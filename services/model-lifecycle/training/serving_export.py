"""Export the serving bundle of a trained pipeline and prove it reproduces the pipeline.

Serving runs a raw XGBoost booster (Triton FIL) behind a thin service that applies
``preprocessing.transform`` with frozen params. This module writes that bundle and, before it is
allowed to leave training, checks that bundle against the sklearn pipeline it came from.

Bundle layout (``out_dir``):

    xgboost.ubj          booster, universal binary JSON
    preprocess.json      frozen params for ``preprocessing.transform``
    feature_order.json   model input columns, in matrix order
    reason_map.json      feature -> reason code, explainable features only
    feast_metadata.yaml  copy of the training run's Feast contract
    golden.parquet       raw inputs, float32 matrix, probability and margin from the pipeline
    score_bins.json      equal-population bins of P(default) on the holdout sample: the PSI baseline
    feature_bins.json    bins per raw model input on the reference (training) sample: the CSI baseline
    manifest.json        sha256 of every file above, feature_set_sha256, params digest, versions

``golden.parquet`` holds model inputs only. Direct identifiers (names, phones, SK_ID_CURR) are never
model inputs, so they are dropped by construction: only columns named in the preprocessing spec are
kept.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
from typing import Any

import numpy as np
import pandas as pd
import xgboost

import preprocessing
from validation import bins as _bins
from feature_catalog.catalog import Catalog
from feature_catalog.export import reason_map

from serving_bundle import BUNDLE_SCHEMA_VERSION, BundleError, parse_manifest, verify_digest

PROBA_TOLERANCE = 1e-6
_MODEL, _PARAMS, _ORDER, _REASONS, _FEAST, _GOLDEN, _MANIFEST, _SCORE_BINS, _FEATURE_BINS = (
    "xgboost.ubj",
    "preprocess.json",
    "feature_order.json",
    "reason_map.json",
    "feast_metadata.yaml",
    "golden.parquet",
    "manifest.json",
    "score_bins.json",
    "feature_bins.json",
)
_HASHED = (_MODEL, _PARAMS, _ORDER, _REASONS, _FEAST, _GOLDEN, _SCORE_BINS, _FEATURE_BINS)
_MATRIX_PREFIX = "x__"


class SkewError(RuntimeError):
    """The serving bundle does not reproduce the training pipeline."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")


def _steps(pipe: Any) -> tuple[Any, xgboost.XGBClassifier]:
    # Duck-typed on params_: the module is imported as ``training.feature_preprocessing`` by some
    # entry points and as ``feature_preprocessing`` by others, which makes isinstance unreliable.
    steps = getattr(pipe, "named_steps", None)
    if not steps or not hasattr(steps.get("pre"), "params_") or not isinstance(
        steps.get("clf"), xgboost.XGBClassifier
    ):
        raise TypeError("Serving export needs Pipeline([('pre', CatalogPreprocessor), ('clf', XGBClassifier)])")
    return steps["pre"], steps["clf"]


def export_serving_artifacts(
    pipe: Any,
    X_raw_sample: pd.DataFrame,
    out_dir: str | Path,
    *,
    feature_set_sha256: str,
    feast_metadata_path: str | Path,
    golden_rows: int = 1000,
    random_state: int = 42,
    reference_frame: pd.DataFrame | None = None,
) -> dict:
    """Write the serving bundle to ``out_dir`` and return its manifest.

    Raises :class:`SkewError` when the bundle, reloaded from disk, does not reproduce
    ``pipe.predict_proba`` on the golden rows to within 1e-6.

    ``X_raw_sample`` (the holdout) is scored in full to build ``score_bins.json``. ``reference_frame`` (the training
    frame, raw values) builds ``feature_bins.json``; it defaults to ``X_raw_sample``.
    """
    pre, clf = _steps(pipe)
    params = pre.params_
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    inputs = list(params["feature_order"])
    missing = [column for column in inputs if column not in X_raw_sample]
    if missing:
        raise ValueError(f"Sample is missing model inputs: {missing}")
    if len(X_raw_sample) == 0:
        raise ValueError("Sample is empty")
    raw = X_raw_sample[inputs]
    full_sample = raw
    if len(raw) > golden_rows:
        raw = raw.sample(n=golden_rows, random_state=random_state)
    raw = raw.reset_index(drop=True)

    booster = clf.get_booster()
    booster.save_model(out / _MODEL)
    _write_json(out / _PARAMS, params)
    _write_json(out / _ORDER, inputs)
    _write_json(out / _REASONS, reason_map(Catalog.load(), inputs))
    shutil.copyfile(feast_metadata_path, out / _FEAST)

    matrix = preprocessing.transform(params, raw)
    golden = raw.copy()
    for position, column in enumerate(inputs):
        golden[_MATRIX_PREFIX + column] = matrix[:, position]
    golden["proba"] = pipe.predict_proba(raw)[:, 1].astype(np.float64)
    golden["margin"] = booster.inplace_predict(matrix, predict_type="margin").astype(np.float64)
    golden.to_parquet(out / _GOLDEN, index=False)

    holdout_scores = pipe.predict_proba(full_sample)[:, 1]
    _write_json(
        out / _SCORE_BINS,
        _bins.score_bins(holdout_scores, sample=f"holdout, {len(full_sample)} rows"),
    )
    reference = full_sample if reference_frame is None else reference_frame[inputs]
    _write_json(
        out / _FEATURE_BINS,
        _bins.feature_bins(
            reference,
            inputs,
            categorical=list(params.get("categorical", {})),
            sample=("training frame" if reference_frame is not None else "holdout") + f", {len(reference)} rows",
        ),
    )

    manifest = {
        "bundle_schema_version": BUNDLE_SCHEMA_VERSION,
        "feature_set_sha256": feature_set_sha256,
        "preprocess_params_sha256": preprocessing.params_digest(params),
        "xgboost_version": xgboost.__version__,
        "n_features": int(booster.num_features()),
        "golden_rows": int(len(golden)),
        "files": {name: _sha256(out / name) for name in _HASHED},
    }
    _write_json(out / _MANIFEST, manifest)
    verify_serving_artifacts(out)
    return manifest


def verify_serving_artifacts(bundle_dir: str | Path) -> None:
    """Re-run the serving path from the files on disk and compare with the golden rows.

    This is what serving executes: load ``preprocess.json`` and ``xgboost.ubj``, transform raw
    inputs, predict. It also checks the manifest hashes when a manifest exists. Raises
    :class:`SkewError` on any mismatch.
    """
    bundle = Path(bundle_dir)
    manifest_path = bundle / _MANIFEST
    if manifest_path.exists():
        try:
            manifest = parse_manifest(manifest_path.read_bytes())
            for name in manifest["files"]:
                verify_digest(manifest, name, _sha256(bundle / name))
        except (BundleError, OSError) as exc:
            raise SkewError(f"file or digest does not match the manifest: {exc}") from exc

    params = json.loads((bundle / _PARAMS).read_text(encoding="utf-8"))
    order = params["feature_order"]
    if order != json.loads((bundle / _ORDER).read_text(encoding="utf-8")):
        raise SkewError("feature_order.json disagrees with preprocess.json")
    feature_bins_path = bundle / _FEATURE_BINS
    if feature_bins_path.exists():
        binned = json.loads(feature_bins_path.read_text(encoding="utf-8"))["features"]
        if sorted(binned) != sorted(order):
            raise SkewError("feature_bins.json does not cover exactly the model inputs")
    golden = pd.read_parquet(bundle / _GOLDEN)
    if golden.empty:
        raise SkewError("golden.parquet has no rows")
    raw = golden[order]
    matrix = preprocessing.transform(params, raw)
    stored = golden[[_MATRIX_PREFIX + column for column in order]].to_numpy(dtype=np.float32)
    if not np.array_equal(matrix, stored):
        raise SkewError("Transformed matrix differs from the golden matrix")

    booster = xgboost.Booster()
    booster.load_model(bundle / _MODEL)
    proba = booster.inplace_predict(matrix)
    margin = booster.inplace_predict(matrix, predict_type="margin")
    worst = float(np.max(np.abs(proba - golden["proba"].to_numpy())))
    worst_margin = float(np.max(np.abs(margin - golden["margin"].to_numpy())))
    if not (worst <= PROBA_TOLERANCE) or not (worst_margin <= 10 * PROBA_TOLERANCE):
        raise SkewError(
            f"Serving path differs from the training pipeline: max |proba diff|={worst:.3g}, "
            f"max |margin diff|={worst_margin:.3g}"
        )
