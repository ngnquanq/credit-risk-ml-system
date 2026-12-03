import numpy as np
import pandas as pd
import pytest

from validation import gate, model_checks

CFG = model_checks.load_config()


def _data(n=4000, seed=0):
    rng = np.random.default_rng(seed)
    X = pd.DataFrame({
        "AMT_INCOME_TOTAL": rng.uniform(50_000, 300_000, n),
        "DAYS_BIRTH": rng.uniform(-23000, -9500, n),
        "EXT_SOURCE_1": rng.uniform(0.05, 0.95, n),
        "EXT_SOURCE_2": rng.uniform(0.05, 0.95, n),
        "EXT_SOURCE_3": rng.uniform(0.05, 0.95, n),
        "BUREAU_AMT_MAX_OVERDUE_EVER": rng.uniform(0, 5000, n),
        "PREV_REFUSAL_RATE": rng.uniform(0, 1, n),
        "BUREAU_DEBT_TO_CREDIT_RATIO": np.where(rng.uniform(size=n) < 0.7, rng.uniform(0, 1, n), np.nan),
    })
    return X


def _good_model(X):
    z = -1.0 - 3.0 * X["EXT_SOURCE_2"] - 1.5 * X["EXT_SOURCE_1"] - 1.0 * X["EXT_SOURCE_3"] \
        - X["AMT_INCOME_TOTAL"] / 200_000 + X["DAYS_BIRTH"] / 10_000 + X["BUREAU_AMT_MAX_OVERDUE_EVER"] / 5000 \
        + X["PREV_REFUSAL_RATE"]
    return 1 / (1 + np.exp(-z.to_numpy()))


def _labels(p, seed=1):
    return (np.random.default_rng(seed).uniform(size=len(p)) < p).astype(int)


def test_sound_model_passes_every_check():
    X = _data()
    proba = _good_model(X)
    result = model_checks.run(_good_model, X, _labels(proba), proba, CFG)
    assert result["passed"], model_checks.failures(result)
    assert {r["feature"] for r in result["monotonicity"]["features"] if r["status"] == "passed"} >= {"AMT_INCOME_TOTAL", "DAYS_BIRTH"}


def test_injected_monotonicity_breach_fails_the_check():
    X = _data()

    def breached(frame):  # more income raises PD
        return 1 / (1 + np.exp(-(-3 + frame["AMT_INCOME_TOTAL"].to_numpy() / 100_000)))

    proba = breached(X)
    result = model_checks.run(breached, X, _labels(proba), proba, CFG)
    assert not result["passed"]
    failed = [r["feature"] for r in result["monotonicity"]["features"] if r["status"] == "failed"]
    assert failed == ["AMT_INCOME_TOTAL"]
    assert any(line.startswith("monotonicity:AMT_INCOME_TOTAL") for line in model_checks.failures(result))


def test_weak_slice_fails_but_small_slice_is_not_judged():
    X = _data(20000)
    proba = _good_model(X)
    y = _labels(proba)
    no_bureau = X["BUREAU_DEBT_TO_CREDIT_RATIO"].isna().to_numpy()
    rng = np.random.default_rng(5)
    weak = proba.copy()
    weak[no_bureau] = rng.uniform(size=int(no_bureau.sum()))  # no ranking power in that slice only
    cfg = {**CFG, "slices": {**CFG["slices"], "min_slice_size": 500, "min_slice_bads": 20}}
    result = model_checks.slice_discrimination(y, weak, X, cfg)
    by = {(r["slice"], r["value"]): r for r in result["slices"]}
    assert by[("bureau_segment", "no_bureau_rows")]["status"] == "failed"
    assert by[("bureau_segment", "has_bureau_rows")]["status"] == "passed"
    assert not result["passed"]
    tiny = model_checks.slice_discrimination(y, weak, X, {**CFG, "slices": {**CFG["slices"], "min_slice_size": 10**6}})
    assert tiny["passed"] and all(r["status"] == "not_judged" for r in tiny["slices"])


def test_missing_column_is_skipped_not_failed():
    X = _data().drop(columns=["PREV_REFUSAL_RATE"])
    result = model_checks.monotonicity(lambda f: _good_model(f.assign(PREV_REFUSAL_RATE=0.5)), X, CFG)
    assert any(r["feature"] == "PREV_REFUSAL_RATE" and r["status"] == "skipped" for r in result["features"])


class _FakeMlflow:
    def __init__(self):
        self.calls = []

    def log_dict(self, d, path):
        self.calls.append(("dict", path))

    def log_metrics(self, m):
        self.calls.append(("metrics", m))

    def set_tags(self, t):
        self.calls.append(("tags", t))


def test_results_are_logged_and_drive_the_gate():
    X = _data()
    proba = _good_model(X)
    result = model_checks.run(_good_model, X, _labels(proba), proba, CFG)
    fake = _FakeMlflow()
    model_checks.log_to_mlflow(fake, result)
    assert ("dict", "validation/model_checks.json") in fake.calls
    assert ("tags", {"validation.model_checks": "passed"}) in fake.calls

    good = {"val_auc": 0.76, "val_mean_pred": 0.081, "val_observed_rate": 0.080}
    approved = {"validation.approved": "true", "signoff.development": "approved@2026-12-01T00:00:00Z", "signoff.development.by": "owner",
        "signoff.model_validation": "approved@2026-12-01T00:00:00Z", "signoff.model_validation.by": "validator"}
    assert gate.champion_ready({**approved, "validation.model_checks": "passed"}, good, gate.Thresholds(require_model_checks=True))[0]
    ok, reasons = gate.champion_ready({**approved, "validation.model_checks": "failed"}, good)
    assert not ok and reasons[0].startswith("model_checks_failed")
    assert gate.champion_ready(approved, good)[0]  # legacy runs pass unless the checks are required
    ok, reasons = gate.champion_ready(approved, good, gate.Thresholds(require_model_checks=True))
    assert not ok and reasons[0].startswith("model_checks_missing")
    assert gate.Thresholds.from_env({"VALIDATION_REQUIRE_MODEL_CHECKS": "true"}).require_model_checks is True
    with pytest.raises(ValueError):
        gate.Thresholds.from_env({"VALIDATION_REQUIRE_MODEL_CHECKS": "maybe"})
