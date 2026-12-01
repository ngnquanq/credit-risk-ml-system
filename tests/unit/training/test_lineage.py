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
