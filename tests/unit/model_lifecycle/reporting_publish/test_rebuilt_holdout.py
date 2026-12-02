"""The holdout is rebuilt as train_register.py splits it and is verified against the bundle's score bins."""

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from sklearn.model_selection import train_test_split

from preprocessing import fit
from reporting_publish import holdout, main as job
from validation import bins

rng = np.random.default_rng(5)
N = 3000


def _source(tmp_path):
    frame = pd.DataFrame({"A": rng.normal(size=N), "B": rng.normal(size=N)})
    frame["TARGET"] = (rng.random(N) < 1 / (1 + np.exp(-(frame["A"] - 2)))).astype(int)
    frame["EXTRA_ID_LIKE"] = np.arange(N)  # a column outside the feature set must never reach the holdout
    path = tmp_path / "complete_feature_dataset.csv"
    frame.to_csv(path, index=False)
    return path, frame


class Booster:
    def inplace_predict(self, matrix):
        return 1 / (1 + np.exp(-matrix[:, 0]))


def _bundle(tmp_path, frame, seed=42, test_size=0.2):
    """A bundle whose score_bins.json was built on the true holdout, as the training run does."""
    params = fit(frame[["A", "B"]], {"num_other": ["A", "B"]})
    bundle = holdout.Bundle.__new__(holdout.Bundle)
    bundle.params, bundle.order, bundle.root, bundle._booster = params, params["feature_order"], tmp_path, Booster()
    _, X_test, _, _ = train_test_split(frame[bundle.order], frame["TARGET"], test_size=test_size, random_state=seed,
                                       stratify=frame["TARGET"])
    bundle.score_bins = bins.score_bins(bundle.predict(X_test), sample=f"holdout, {len(X_test)} rows")
    return bundle


def test_rebuilt_holdout_matches_the_bundle_and_is_labelled(tmp_path):
    path, frame = _source(tmp_path)
    bundle = _bundle(tmp_path, frame)
    out = holdout.score_rebuilt(bundle, path, "1", {})
    summary = out["model_dev_summary"][0]
    assert summary["population"] == "Kaggle holdout, rebuilt (seed 42), verified against bundle score bins"
    assert summary["applications"] == int(round(N * 0.2)) and len(out["model_dev_gains"]) == 10
    assert "EXTRA_ID_LIKE" not in str(out)


def test_seed_and_test_size_come_from_the_run_then_lineage_then_defaults():
    assert holdout.split_settings({"random_state": "7", "test_size": "0.3"}) == (0.3, 7)
    assert holdout.split_settings({}, {"code": {"seed": 11}}) == (0.2, 11)
    assert holdout.split_settings({}, None) == (0.2, 42)
    assert holdout.split_settings({"test_size": "7"}) == (0.2, 42)


def test_a_different_seed_is_refused_not_published(tmp_path):
    path, frame = _source(tmp_path)
    bundle = _bundle(tmp_path, frame, seed=42)
    with pytest.raises(holdout.HoldoutMismatch):
        holdout.score_rebuilt(bundle, path, "1", {"random_state": "43"})


def test_a_different_row_count_is_refused(tmp_path):
    path, frame = _source(tmp_path)
    bundle = _bundle(tmp_path, frame)
    frame.iloc[:2500].to_csv(path, index=False)
    with pytest.raises(holdout.HoldoutMismatch, match="rows"):
        holdout.score_rebuilt(bundle, path, "1", {})


def test_the_frame_must_carry_the_target_and_every_input(tmp_path):
    path, frame = _source(tmp_path)
    bundle = _bundle(tmp_path, frame)
    frame.drop(columns=["B"]).to_csv(path, index=False)
    with pytest.raises(ValueError, match="lacks model inputs"):
        holdout.score_rebuilt(bundle, path, "1", {})
    frame.drop(columns=["TARGET"]).to_csv(path, index=False)
    with pytest.raises(ValueError, match="TARGET"):
        holdout.score_rebuilt(bundle, path, "1", {})


class ListingClient:
    """A client that can list the run's artifacts: a missing one is decided without a download attempt."""

    def __init__(self, present):
        self.present, self.downloads = present, []

    def list_artifacts(self, run_id, parent=None):
        return [SimpleNamespace(path=p) for p in self.present if p.rpartition("/")[0] == (parent or "")]

    def download_artifacts(self, run_id, artifact, dest):
        self.downloads.append(artifact)
        raise AssertionError("must not be called for an artifact that is not listed")


def test_a_missing_artifact_fails_fast_without_a_download(tmp_path):
    client = ListingClient(present=["serving/xgboost.ubj"])
    assert job._download(client, "run", "staging/holdout.parquet", tmp_path) is None
    assert client.downloads == []


def test_a_client_that_cannot_list_still_falls_back_to_the_download(tmp_path):
    class Plain:
        def download_artifacts(self, run_id, artifact, dest):
            raise FileNotFoundError(artifact)

    assert job._download(Plain(), "run", "staging/holdout.parquet", tmp_path) is None


def test_fast_fail_defaults_do_not_override_the_operator():
    assert int(job.FAST_FAIL_ENV["MLFLOW_HTTP_REQUEST_MAX_RETRIES"]) <= 2
    assert int(job.FAST_FAIL_ENV["MLFLOW_HTTP_REQUEST_TIMEOUT"]) <= 30
