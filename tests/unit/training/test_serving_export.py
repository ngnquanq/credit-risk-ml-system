import hashlib
import json

import numpy as np
import pandas as pd
import pytest
from sklearn.pipeline import Pipeline
from xgboost import XGBClassifier

from training.feature_preprocessing import build_preprocessor, load_feature_set
from training.serving_export import SkewError, export_serving_artifacts, verify_serving_artifacts
import preprocessing

FILES = {"xgboost.ubj", "preprocess.json", "feature_order.json", "reason_map.json",
         "feast_metadata.yaml", "golden.parquet", "score_bins.json", "feature_bins.json"}


def _synthetic(n=600, seed=0):
    feature_set = load_feature_set("legacy-v1")
    rng = np.random.default_rng(seed)
    frame = pd.DataFrame(index=range(n))
    signal = np.zeros(n)
    for column in feature_set.columns:
        if column in feature_set.group("cat"):
            frame[column] = rng.choice(["a", "b", "c"], size=n)
            signal += (frame[column] == "a") * 0.5
        else:
            frame[column] = rng.normal(size=n) * 100
            signal += frame[column] / 200
        frame.loc[rng.choice(n, 40, replace=False), column] = np.nan
    y = (signal + rng.normal(size=n) > 0.5).astype(int)
    return feature_set, frame, y


@pytest.fixture()
def exported(tmp_path):
    feature_set, X, y = _synthetic()
    pipe = Pipeline([
        ("pre", build_preprocessor(feature_set=feature_set)),
        ("clf", XGBClassifier(n_estimators=15, max_depth=3, random_state=0, n_jobs=1)),
    ]).fit(X, y)
    feast = tmp_path / "in" / "feast_metadata.yaml"
    feast.parent.mkdir()
    feast.write_text("feature_set_version: legacy-v1\n")
    out = tmp_path / "serving"
    manifest = export_serving_artifacts(
        pipe, X.assign(SK_ID_CURR=range(len(X))), out,
        feature_set_sha256=feature_set.digest, feast_metadata_path=feast, golden_rows=250,
    )
    return pipe, X, out, manifest, feature_set


def test_bundle_files_and_manifest(exported):
    pipe, X, out, manifest, feature_set = exported
    assert {p.name for p in out.iterdir()} == FILES | {"manifest.json"}
    assert json.loads((out / "manifest.json").read_text()) == manifest
    assert set(manifest["files"]) == FILES
    for name, digest in manifest["files"].items():
        assert hashlib.sha256((out / name).read_bytes()).hexdigest() == digest
    params = json.loads((out / "preprocess.json").read_text())
    assert manifest["feature_set_sha256"] == feature_set.digest
    assert manifest["preprocess_params_sha256"] == preprocessing.params_digest(params)
    assert manifest["n_features"] == len(feature_set.columns)
    assert manifest["golden_rows"] == 250
    assert json.loads((out / "feature_order.json").read_text()) == params["feature_order"]
    assert (out / "feast_metadata.yaml").read_text() == "feature_set_version: legacy-v1\n"


def test_golden_rows_hold_model_inputs_only_and_match_the_pipeline(exported):
    pipe, X, out, manifest, feature_set = exported
    golden = pd.read_parquet(out / "golden.parquet")
    raw_columns = [c for c in golden.columns if not c.startswith("x__") and c not in ("proba", "margin")]
    assert sorted(raw_columns) == sorted(feature_set.columns)
    assert "SK_ID_CURR" not in golden.columns
    proba = pipe.predict_proba(golden[raw_columns])[:, 1]
    assert np.abs(proba - golden["proba"]).max() <= 1e-6


def test_serving_path_reproduces_pipeline_on_unseen_rows(exported):
    pipe, X, out, *_ = exported
    import xgboost

    params = json.loads((out / "preprocess.json").read_text())
    booster = xgboost.Booster()
    booster.load_model(out / "xgboost.ubj")
    fresh = _synthetic(n=300, seed=99)[1]
    fresh.loc[:20, load_feature_set("legacy-v1").group("cat")[0]] = "UNSEEN"
    served = booster.inplace_predict(preprocessing.transform(params, fresh))
    assert np.abs(served - pipe.predict_proba(fresh)[:, 1]).max() <= 1e-6


def test_verify_passes_on_a_clean_bundle(exported):
    verify_serving_artifacts(exported[2])


def test_corrupted_params_fail_the_check(exported):
    out = exported[2]
    (out / "manifest.json").unlink()  # isolate the numeric check from the hash check
    params = json.loads((out / "preprocess.json").read_text())
    column = next(iter(params["numeric"]))
    params["numeric"][column]["impute"] += 1.0
    (out / "preprocess.json").write_text(json.dumps(params))
    with pytest.raises(SkewError):
        verify_serving_artifacts(out)


def test_corrupted_file_fails_the_manifest_check(exported):
    out = exported[2]
    (out / "xgboost.ubj").write_bytes((out / "xgboost.ubj").read_bytes() + b"\0")
    with pytest.raises(SkewError, match="manifest"):
        verify_serving_artifacts(out)


def test_export_aborts_when_the_params_do_not_match_the_booster(tmp_path, monkeypatch):
    feature_set, X, y = _synthetic()
    pipe = Pipeline([
        ("pre", build_preprocessor(feature_set=feature_set)),
        ("clf", XGBClassifier(n_estimators=10, max_depth=3, random_state=0, n_jobs=1)),
    ]).fit(X, y)
    real = preprocessing.params_digest
    original_write = json.dumps

    def skewed_dumps(payload, *args, **kwargs):
        if isinstance(payload, dict) and "numeric" in payload:
            payload = json.loads(original_write(payload))
            for stats in payload["numeric"].values():
                stats["impute"] += 5.0
        return original_write(payload, *args, **kwargs)

    feast = tmp_path / "feast.yaml"
    feast.write_text("a: 1\n")
    import training.serving_export as module

    monkeypatch.setattr(module.json, "dumps", skewed_dumps)
    with pytest.raises(SkewError):
        export_serving_artifacts(pipe, X, tmp_path / "out", feature_set_sha256="x", feast_metadata_path=feast)
    assert real is preprocessing.params_digest


def test_export_rejects_non_xgboost_pipelines(tmp_path):
    from sklearn.linear_model import LogisticRegression

    feature_set, X, y = _synthetic(n=100)
    pipe = Pipeline([("pre", build_preprocessor(feature_set=feature_set)), ("clf", LogisticRegression(max_iter=500))]).fit(X, y)
    with pytest.raises(TypeError):
        export_serving_artifacts(pipe, X, tmp_path / "o", feature_set_sha256="x", feast_metadata_path=tmp_path)


def test_bundle_carries_score_and_feature_bins(exported):
    pipe, X, out, manifest, feature_set = exported
    score = json.loads((out / "score_bins.json").read_text())
    assert score["kind"] == "score_bins" and score["sample_size"] == len(X)
    assert len(score["edges"]) == score["n_bins"] - 1 == len(score["expected_share"]) - 1
    assert score["edges"] == sorted(set(score["edges"]))
    assert abs(sum(score["expected_share"]) - 1) < 1e-9
    assert all(abs(share - 0.1) < 0.02 for share in score["expected_share"])  # 600 rows, deciles

    features = json.loads((out / "feature_bins.json").read_text())["features"]
    assert sorted(features) == sorted(feature_set.columns)
    cats = set(feature_set.group("cat"))
    for name, spec in features.items():
        assert spec["type"] == ("categorical" if name in cats else "numeric")
        assert abs(sum(spec["expected_share"]) - 1) < 1e-9
    assert manifest["files"]["score_bins.json"] == hashlib.sha256((out / "score_bins.json").read_bytes()).hexdigest()


def test_feature_bins_use_the_reference_frame_when_given(tmp_path):
    feature_set, X, y = _synthetic()
    pipe = Pipeline([
        ("pre", build_preprocessor(feature_set=feature_set)),
        ("clf", XGBClassifier(n_estimators=5, max_depth=2, random_state=0, n_jobs=1)),
    ]).fit(X, y)
    feast = tmp_path / "f.yaml"
    feast.write_text("a: 1\n")
    export_serving_artifacts(pipe, X.iloc[:100], tmp_path / "o", feature_set_sha256="x",
                             feast_metadata_path=feast, reference_frame=X)
    bins = json.loads((tmp_path / "o" / "feature_bins.json").read_text())
    assert bins["sample_size"] == len(X) and bins["sample"].startswith("training frame")
    verify_serving_artifacts(tmp_path / "o")
