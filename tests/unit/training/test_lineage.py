import json

import pandas as pd
import pytest

from training.lineage import LineageError, dataset_digest, freeze_staged_frame, stage_frame


def test_digest_is_independent_of_row_order_and_changes_with_values():
    frame = pd.DataFrame({"A": [2, 1], "B": ["y", "x"], "TARGET": [0, 1]})
    assert dataset_digest(frame) == dataset_digest(frame.iloc[::-1])
    changed = frame.copy()
    changed.loc[0, "A"] = 3
    assert dataset_digest(frame) != dataset_digest(changed)


def test_stage_parquet_and_freeze_are_verified_and_write_once(tmp_path):
    frame = pd.DataFrame({"A": [2.0, 1.0], "B": ["y", "x"], "TARGET": [0, 1]})
    lineage = stage_frame(frame, tmp_path / "stage")
    assert json.loads((tmp_path / "stage" / "profile.json").read_text())["rows"] == 2
    frozen = freeze_staged_frame(tmp_path / "stage", tmp_path / "frozen", lineage["dataset"]["digest"])
    assert dataset_digest(pd.read_parquet(frozen)) == lineage["dataset"]["digest"]
    assert freeze_staged_frame(tmp_path / "stage", tmp_path / "frozen", lineage["dataset"]["digest"]) == frozen
    with pytest.raises(LineageError, match="digest mismatch"):
        freeze_staged_frame(tmp_path / "stage", tmp_path / "other", "sha256:invalid")


def test_staging_rejects_direct_identifiers(tmp_path):
    with pytest.raises(LineageError, match="forbidden columns"):
        stage_frame(pd.DataFrame({"SK_ID_CURR": [1001], "A": [1.0]}), tmp_path / "stage")


def test_holdout_is_staged_with_target_and_its_own_digest_and_never_with_ids(tmp_path):
    from training.lineage import stage_holdout

    frame = pd.DataFrame({"A": [2.0, 1.0, 3.0], "B": ["y", "x", "y"], "TARGET": [0, 1, 0]})
    entry = stage_holdout(frame, tmp_path / "stage")
    staged = pd.read_parquet(tmp_path / "stage" / "holdout.parquet")
    assert "TARGET" in staged.columns and list(staged.columns) == ["A", "B", "TARGET"]
    assert entry == {"digest": dataset_digest(frame), "rows": 3, "columns": 3, "staged_frame": "holdout.parquet"}
    # the training frame's digest and file are untouched by staging the holdout
    training = stage_frame(frame.iloc[:2], tmp_path / "stage")
    assert training["dataset"]["digest"] != entry["digest"] and training["staged_frame"] == "training.parquet"
    with pytest.raises(LineageError, match="forbidden columns"):
        stage_holdout(frame.assign(SK_ID_CURR=[1, 2, 3]), tmp_path / "other")


def test_training_run_stages_the_holdout_where_reporting_reads_it():
    from pathlib import Path

    root = Path(__file__).resolve().parents[3] / "services" / "model-lifecycle"
    train = (root / "training" / "train_register.py").read_text(encoding="utf-8")
    assert 'holdout_frame = X_test.copy()' in train and 'holdout_frame["TARGET"] = y_test.to_numpy()' in train
    assert 'lineage["holdout"] = stage_holdout(holdout_frame, lineage_root)' in train  # digest recorded before lineage.json
    assert train.index('lineage["holdout"]') < train.index('mlflow.log_dict(lineage, "lineage.json")')
    assert 'mlflow.log_artifact(str(lineage_root / "holdout.parquet"), artifact_path="staging")' in train
    reporting = (root / "reporting-publish" / "main.py").read_text(encoding="utf-8")
    assert 'HOLDOUT_ARTIFACT' in reporting and '"staging/holdout.parquet"' in reporting
