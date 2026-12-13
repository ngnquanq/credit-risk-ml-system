from pathlib import Path

import pandas as pd
import pytest

from training.pipeline_splits import row_identity, split_snapshot, tuning_split, verify_split_lineage
from validation.gate import Thresholds, champion_ready


def test_tuning_identities_must_match_development_and_exclude_every_holdout_row(tmp_path):
    data = tmp_path / "training.csv"
    pd.DataFrame({"SK_ID_CURR": range(1001, 1101), "TARGET": [0, 1] * 50}).to_csv(data, index=False)
    with pytest.raises(ValueError, match="SHA256"):
        split_snapshot(data, {"retraining_source": {"snapshot_sha256": "0" * 64}}, "sk_id_curr")
    development, holdout, _ = split_snapshot(data, {}, "sk_id_curr")
    train, validation = tuning_split(development)
    reported = {"train": row_identity(train), "validation": row_identity(validation)}
    assert len(development) == 80 and len(holdout) == 20
    assert len(train) == 64 and len(validation) == 16
    assert set(development.index).isdisjoint(holdout.index)
    assert verify_split_lineage(development, holdout, reported)["holdout"] == row_identity(holdout)
    assert set(reported["train"]) == {"rows", "row_ids_sha256"}
    with pytest.raises(ValueError, match="identities overlap"):
        verify_split_lineage(development, development.iloc[:1], reported)
    with pytest.raises(ValueError, match="identities differ"):
        verify_split_lineage(development, holdout, {"train": row_identity(holdout), "validation": reported["validation"]})


def test_pipeline_passes_only_development_artifact_to_ray():
    import ast

    pipeline = Path(__file__).resolve().parents[3] / "services/model-lifecycle/pipeline/pipeline.py"
    tree = ast.parse(pipeline.read_text())
    by_function = {
        node.func.id: {kw.arg: ast.unparse(kw.value) for kw in node.keywords}
        for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert by_function["ray_tune_hyperparams"]["data"] == "split.outputs['development']"
    registration = by_function["train_and_register"]
    assert registration["holdout"] == "split.outputs['holdout']"
    assert registration["development"] == "split.outputs['development']"
    assert registration["source_sha256"] == "split.outputs['Output']"


def test_pre_split_kfp_evidence_cannot_be_approved():
    metrics = {"val_auc": 0.8, "val_mean_pred": 0.2, "val_observed_rate": 0.2, "auc_ci_lower": 0.77}
    tags = {"validation.approved": "true"}
    thresholds = Thresholds(require_dual_key=False)
    ready, reasons = champion_ready(tags, metrics, thresholds)
    assert not ready and len(reasons) == 1 and reasons[0].startswith("tuning_exposed")
    assert champion_ready({**tags, "validation.evidence": "independent_outer_holdout"}, metrics, thresholds) == (True, [])


def test_snapshot_fetch_verifies_tls():
    """The fetch component must not switch certificate validation off (kfp is not installed in the unit env)."""
    root = Path(__file__).resolve().parents[3] / "services/model-lifecycle/pipeline"
    for name in ("pipeline.py", "training_pipeline.yaml"):
        assert "verify=False" not in (root / name).read_text(), name
