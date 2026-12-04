"""End-to-end Feast schema -> ScoringEngine -> XGBoost booster parity tests (E2 / ADR-0003 / ADR-0018)."""

import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.pipeline import Pipeline
from xgboost import XGBClassifier
import yaml

from training.feature_preprocessing import build_preprocessor, load_feature_set
from training.serving_export import export_serving_artifacts

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location(
    "feast_scoring_parity", ROOT / "scripts" / "parity" / "feast_scoring_parity.py"
)
parity = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(parity)


def _synthetic_governed_frame(feature_set, n: int = 80) -> tuple[pd.DataFrame, pd.Series]:
    rng = np.random.default_rng(7)
    cat_cols = set(feature_set.group("cat"))
    data = {}
    for col in feature_set.columns:
        if col in cat_cols:
            choices = (
                ["Cash loans", "Revolving loans"]
                if "CONTRACT" in col
                else ["Working", "State servant", "Pensioner"]
            )
            vals = list(rng.choice(choices, size=n))
            vals[0] = None
            data[col] = vals
        elif "DAYS_" in col:
            vals = rng.uniform(-20000, -1000, size=n)
            vals[1] = np.nan
            data[col] = vals
        elif "EXT_SOURCE" in col or "RATIO" in col or "SHARE" in col:
            vals = rng.uniform(0.05, 0.95, size=n)
            vals[2] = np.nan
            data[col] = vals
        else:
            vals = rng.uniform(10_000, 500_000, size=n)
            vals[3] = np.nan
            data[col] = vals
    y = pd.Series((rng.random(n) < 0.2).astype(int), name="TARGET")
    return pd.DataFrame(data), y


def test_live_feast_schemas_cover_v2_no_gender_reject_protected_gender_and_expose_segment_feature():
    summary = parity.check_feature_sets_against_feast()
    assert summary["feature_sets"]["v2-no-gender"]["n_features"] == summary["feature_sets"]["v2-no-gender"]["resolved_refs"]
    assert summary["legacy_gender_rejected"] is True
    assert summary["segment_feature"] == "BUREAU_TOTAL_COUNT"


def test_exported_bundle_reproduces_golden_probabilities_and_shap_through_feast_wire_types(tmp_path):
    feature_set = load_feature_set("v2-no-gender")
    X, y = _synthetic_governed_frame(feature_set, n=80)
    pipe = Pipeline([
        ("pre", build_preprocessor(feature_set=feature_set)),
        ("clf", XGBClassifier(n_estimators=16, max_depth=3, learning_rate=0.1, eval_metric="logloss", random_state=42)),
    ])
    pipe.fit(X.iloc[:50], y.iloc[:50])

    feast_meta_path = tmp_path / "feast_metadata.yaml"
    feast_meta_path.write_text(
        yaml.safe_dump({
            "feature_set_version": feature_set.version,
            "feature_set_sha256": feature_set.digest,
            "selected_features": feature_set.columns,
            "feature_mapping": {c.lower(): c for c in feature_set.columns},
        }),
        encoding="utf-8",
    )
    bundle_dir = tmp_path / "bundle"
    export_serving_artifacts(
        pipe,
        X.iloc[50:].reset_index(drop=True),
        bundle_dir,
        feature_set_sha256=feature_set.digest,
        feast_metadata_path=feast_meta_path,
        reference_frame=X.iloc[:50],
    )

    report = parity.verify_bundle_via_feast(bundle_dir)
    assert report["parity_ok"] is True
    assert report["rows_checked"] == 30
    assert report["shap_non_additive_rows"] == 0
    assert report["thin_file_referral_verified"] is True
    assert parity.main(["--bundle-dir", str(bundle_dir)]) == 0
    assert parity.main(["--schema-only"]) == 0
