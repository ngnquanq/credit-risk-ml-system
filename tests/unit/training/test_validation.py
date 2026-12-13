import numpy as np
import pandas as pd
import pytest

from validation import bins, gate, metrics, report, stability


def test_score_bins_are_deciles_with_strictly_increasing_edges():
    proba = np.random.default_rng(0).uniform(size=10_000)
    spec = bins.score_bins(proba)
    assert spec["n_bins"] == 10 and not spec["merged_ties"]
    assert all(b > a for a, b in zip(spec["edges"], spec["edges"][1:]))
    assert all(abs(s - 0.1) < 0.002 for s in spec["expected_share"])
    assert abs(sum(spec["expected_share"]) - 1) < 1e-12


def test_score_bins_merge_ties_and_record_real_shares():
    proba = np.r_[np.full(700, 0.05), np.linspace(0.1, 0.9, 300)]
    spec = bins.score_bins(proba)
    assert spec["n_bins"] < 10 and spec["merged_ties"] and spec["n_bins_requested"] == 10
    assert all(b > a for a, b in zip(spec["edges"], spec["edges"][1:]))
    assert spec["expected_share"][0] >= 0.7  # the tied mass sits in one bin
    assert abs(sum(spec["expected_share"]) - 1) < 1e-12


def test_constant_scores_give_one_bin():
    spec = bins.score_bins(np.full(50, 0.2))
    assert spec["edges"] == [] and spec["expected_share"] == [1.0]


def test_assign_is_right_closed_and_nan_goes_to_the_missing_bin():
    index = bins.assign([0.0, 1.0, 1.0001, 2.0, 9.0, np.nan], [1.0, 2.0])
    assert list(index) == [0, 0, 1, 1, 2, 3]


def test_feature_bins_numeric_and_categorical_with_unseen():
    frame = pd.DataFrame({
        "x": np.r_[np.arange(90, dtype=float), [np.nan] * 10],
        "c": ["a"] * 60 + ["b"] * 30 + [None] * 10,
    })
    spec = bins.feature_bins(frame, ["x", "c"], categorical=["c"])["features"]
    assert spec["x"]["expected_share"][-1] == pytest.approx(0.1)  # NaN bin
    assert spec["c"]["categories"] == ["a", "b", bins.MISSING]
    assert spec["c"]["expected_share"] == pytest.approx([0.6, 0.3, 0.1, 0.0])
    live = pd.Series(["a", "zzz", "zzz", None])
    assert bins.actual_shares(spec["c"], live) == pytest.approx([0.25, 0.0, 0.25, 0.5])


def test_psi_identical_is_zero_and_matches_a_hand_computed_case():
    assert stability.psi([0.5, 0.5], [0.5, 0.5]) == 0.0
    # (0.6-0.5)ln(0.6/0.5) + (0.4-0.5)ln(0.4/0.5) = 0.1*0.182322 + 0.1*0.223144
    assert stability.psi([0.5, 0.5], [0.6, 0.4]) == pytest.approx(0.0405465, abs=1e-6)
    assert stability.psi([0.5, 0.5], [1.0, 0.0]) > 1.0  # an emptied bin is finite thanks to epsilon


@pytest.mark.parametrize("value,expected", [(0.05, "stable"), (0.0999, "stable"), (0.10, "investigate"),
                                            (0.25, "shift"), (0.2501, "shift")])
def test_psi_status_thresholds(value, expected):
    assert stability.status(value) == expected


def test_metrics_on_a_synthetic_set_with_known_auc():
    rng = np.random.default_rng(1)
    y = (rng.uniform(size=40_000) < 0.2).astype(int)
    proba = np.where(y == 1, rng.normal(1.0, 1.0, y.size), rng.normal(0.0, 1.0, y.size))
    # Two unit normals one sd apart: AUC = Phi(1/sqrt(2)) = 0.7602
    assert metrics.auc(y, proba) == pytest.approx(0.7602, abs=0.01)
    assert metrics.gini(metrics.auc(y, proba)) == pytest.approx(2 * 0.7602 - 1, abs=0.02)
    assert metrics.auc(y, -proba) == pytest.approx(1 - metrics.auc(y, proba))
    assert metrics.auc([0, 1, 0, 1], [0.5, 0.5, 0.5, 0.5]) == 0.5  # ties
    assert metrics.ks([0, 0, 1, 1], [0.1, 0.2, 0.8, 0.9]) == 1.0
    assert metrics.ks([0, 1, 0, 1], [0.5, 0.5, 0.5, 0.5]) == 0.0
    assert metrics.brier([0, 1], [0.0, 1.0]) == 0.0 and metrics.brier([0, 1], [1.0, 0.0]) == 1.0


def test_calibration_of_a_calibrated_model_has_a_small_gap():
    rng = np.random.default_rng(2)
    proba = rng.uniform(0.01, 0.4, 50_000)
    y = (rng.uniform(size=proba.size) < proba).astype(int)
    summary = metrics.summarise(y, proba)
    assert summary["calibration_gap"] < 0.005
    table = summary["calibration"]
    assert sum(row["count"] for row in table) == proba.size
    assert all(abs(r["mean_predicted"] - r["observed_bad_rate"]) < 0.03 for r in table)


def test_report_marks_oot_unavailable_and_derives_metrics_and_tags():
    rng = np.random.default_rng(3)
    y = (rng.uniform(size=2000) < 0.1).astype(int)
    proba = np.clip(0.1 + 0.2 * (y - 0.1) + rng.normal(0, 0.05, y.size), 0.001, 0.999)
    rep = report.build_report(y, proba)
    assert rep["out_of_time"]["available"] is False and "no application date" in rep["out_of_time"]["reason"]
    m = report.mlflow_metrics(rep)
    assert {"val_auc", "val_gini", "val_ks", "val_brier", "val_mean_pred", "val_observed_rate"} <= set(m)
    assert not any(k.startswith("val_oot_") for k in m)
    tags = report.mlflow_tags(rep)
    assert tags["validation.oot_available"] == "false" and "validation.approved" not in tags
    with_oot = report.build_report(y, proba, y_oot=y, proba_oot=proba)
    assert "val_oot_auc" in report.mlflow_metrics(with_oot)


GOOD = {"val_auc": 0.76, "val_mean_pred": 0.081, "val_observed_rate": 0.080}
APPROVED = {"validation.approved": "true", "signoff.development": "approved@2026-12-01T00:00:00Z", "signoff.development.by": "owner",
            "signoff.model_validation": "approved@2026-12-01T00:00:00Z", "signoff.model_validation.by": "validator"}


def test_gate_passes_with_approval_and_metrics_in_range():
    assert gate.champion_ready(APPROVED, GOOD) == (True, [])


def test_gate_lists_every_failed_rule():
    ok, reasons = gate.champion_ready({}, {"val_auc": 0.65, "val_mean_pred": 0.2, "val_observed_rate": 0.08})
    assert not ok
    joined = " | ".join(reasons)
    assert "not_approved" in joined and "auc_below_min" in joined and "calibration_gap_above_max" in joined


def test_gate_requires_the_validation_metrics():
    ok, reasons = gate.champion_ready(APPROVED, {})
    assert not ok and sum(r.startswith("missing_metric") for r in reasons) == 3


@pytest.mark.parametrize("tag", ["false", "TRUE ", "yes", ""])
def test_gate_approval_tag_values(tag):
    ok, _ = gate.champion_ready({**APPROVED, "validation.approved": tag}, GOOD)
    assert ok is (tag.strip().lower() == "true")


def test_gate_thresholds_are_configurable_and_nan_is_missing():
    strict = gate.Thresholds(min_auc=0.80)
    assert not gate.champion_ready(APPROVED, GOOD, strict)[0]
    assert gate.champion_ready({}, GOOD, gate.Thresholds(require_approval=False, require_dual_key=False))[0]
    assert not gate.champion_ready(APPROVED, {**GOOD, "val_auc": float("nan")})[0]
    env = gate.Thresholds.from_env({"VALIDATION_MIN_AUC": "0.9", "VALIDATION_REQUIRE_APPROVAL": "false"})
    assert env.min_auc == 0.9 and env.require_approval is False and env.max_calibration_gap == 0.02
    with pytest.raises(ValueError):
        gate.Thresholds.from_mapping({"nope": 1})


def test_auc_regression_rule_is_off_by_default():
    metrics = {**GOOD, "val_auc": 0.71, "reference_val_auc": 0.80}
    assert gate.champion_ready(APPROVED, metrics) == (True, [])


def test_auc_regression_rule_bounds_the_drop_against_the_serving_champion():
    t = gate.Thresholds(max_auc_regression=0.005)
    assert gate.champion_ready(APPROVED, {**GOOD, "val_auc": 0.7960, "reference_val_auc": 0.80}, t)[0]
    ok, reasons = gate.champion_ready(APPROVED, {**GOOD, "val_auc": 0.7900, "reference_val_auc": 0.80}, t)
    assert not ok and reasons[0].startswith("auc_regression_above_max")


def test_auc_regression_rule_refuses_when_the_reference_is_missing():
    ok, reasons = gate.champion_ready(APPROVED, GOOD, gate.Thresholds(max_auc_regression=0.005))
    assert not ok and any("reference_val_auc" in r for r in reasons)


def test_auc_regression_setting_is_validated_and_read_from_the_environment():
    with pytest.raises(ValueError):
        gate.Thresholds(max_auc_regression=1.5)
    assert gate.Thresholds.from_env({"VALIDATION_MAX_AUC_REGRESSION": "0.01"}).max_auc_regression == 0.01
    assert gate.Thresholds.from_env({}).max_auc_regression is None
