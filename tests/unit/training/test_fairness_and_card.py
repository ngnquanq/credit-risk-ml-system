"""Tests for E6 / O4 offline fairness evaluation, proxy scan, governed model cards, and gate risk sign-off."""

from types import SimpleNamespace

import numpy as np
import pandas as pd

from validation import fairness, gate

GOOD_METRICS = {"val_auc": 0.76, "val_mean_pred": 0.081, "val_observed_rate": 0.080}
STAMP = "@2026-12-04T00:00:00Z"


def test_disparate_impact_ratio_matches_four_fifths_rule_and_excludes_gender_from_model_inputs():
    # Group F has 60% approval (30/50 < 0.25), Group M has 40% approval (20/50 < 0.25) -> DIR = 0.40 / 0.60 = 0.6667
    proba = np.array([0.10] * 30 + [0.40] * 20 + [0.10] * 20 + [0.40] * 30, dtype=float)
    y = np.array([0, 1] * 50, dtype=int)
    X_model = pd.DataFrame({
        "DAYS_BIRTH": np.linspace(-10000, -22000, 100),
        "AMT_INCOME_TOTAL": np.linspace(90_000, 360_000, 100),
        "EXT_SOURCE_2": np.linspace(0.7, 0.2, 100),
    })
    assert "CODE_GENDER" not in X_model.columns
    audit_df = pd.DataFrame({"CODE_GENDER": ["F"] * 50 + ["M"] * 50})

    report = fairness.evaluate_fairness(y, proba, X_model, audit_df=audit_df, approve_below=0.25)
    assert report["dir_gender"] == 0.6667
    assert report["fairness_review_required"] is True
    assert set(report["dimensions"]) == {"gender", "age_band", "income_band"}
    tags = fairness.tags_for_version(report)
    assert tags == {"fairness_review_required": "true", "dir_gender": "0.6667"}


def test_proxy_scan_flags_feature_carrying_protected_attribute_information():
    gender = pd.Series(["F"] * 60 + ["M"] * 60)
    X_model = pd.DataFrame({
        "HIGH_PROXY_INCOME_TYPE": ["Maternity leave"] * 55 + ["Working"] * 5 + ["Working"] * 60,
        "UNCORRELATED_SCORE": [0.2, 0.4, 0.6, 0.8] * 30,
    })
    scan = fairness.proxy_scan(X_model, gender)
    assert scan["available"] is True
    assert "HIGH_PROXY_INCOME_TYPE" in scan["flagged"]
    assert "UNCORRELATED_SCORE" not in scan["flagged"]
    assert scan["scores"]["HIGH_PROXY_INCOME_TYPE"] > 0.5


def test_gate_requires_third_risk_management_signoff_when_fairness_review_required():
    base_tags = {
        "validation.approved": "true",
        "registry.version": "9",
        "run.mlflow.user": "trainer",
        "signoff.development": "approved" + STAMP,
        "signoff.development.by": "dev-owner",
        "signoff.model_validation": "approved" + STAMP,
        "signoff.model_validation.by": "validator",
    }
    # Fair candidate (fairness_review_required=false) passes with 2 keys
    ok_fair, reasons_fair = gate.champion_ready({**base_tags, "fairness_review_required": "false"}, GOOD_METRICS)
    assert ok_fair and reasons_fair == []

    # Candidate with DIR < 0.80 requires risk_management sign-off from a third distinct person
    flagged = {**base_tags, "fairness_review_required": "true"}
    ok_blocked, reasons_blocked = gate.champion_ready(flagged, GOOD_METRICS)
    assert not ok_blocked and any("signoff.risk_management" in r for r in reasons_blocked)

    # Same person signing risk_management is rejected
    duplicate_signer = {
        **flagged,
        "signoff.risk_management": "approved" + STAMP,
        "signoff.risk_management.by": "validator",
    }
    ok_dup, reasons_dup = gate.champion_ready(duplicate_signer, GOOD_METRICS)
    assert not ok_dup and any("signers_not_distinct" in r for r in reasons_dup)

    # Distinct risk owner resolves fairness_review_required
    resolved = {
        **flagged,
        "signoff.risk_management": "approved" + STAMP,
        "signoff.risk_management.by": "chief-risk-officer",
    }
    assert gate.champion_ready(resolved, GOOD_METRICS) == (True, [])


def test_model_card_and_threshold_policy_rendering_and_mlflow_logging():
    y = np.array([0, 0, 0, 1] * 25, dtype=int)
    proba = np.linspace(0.05, 0.55, 100)
    X_model = pd.DataFrame({
        "DAYS_BIRTH": np.linspace(-11000, -21000, 100),
        "AMT_INCOME_TOTAL": np.linspace(100_000, 300_000, 100),
    })
    audit_df = pd.DataFrame({"CODE_GENDER": ["F", "M"] * 50})
    report = fairness.evaluate_fairness(y, proba, X_model, audit_df=audit_df)

    card = fairness.render_model_card(
        model_name="credit_risk_model",
        model_type="xgboost",
        feature_set_version="v2-no-gender",
        feature_set_sha256="abc123",
        n_features=23,
        protected_excluded=["CODE_GENDER"],
        dataset_digest="sha256:deadbeef",
        train_rows=800,
        holdout_rows=100,
        metrics_summary={"auc": 0.771, "aucpr": 0.251, "brier": 0.068, "ece": 0.012},
        fairness_report=report,
        git_commit="4924cad",
    )
    policy_md = fairness.render_threshold_policy(y, proba, eval_threshold=0.30)

    assert "v2-no-gender" in card and "CODE_GENDER" in card and "Subgroup Fairness" in card
    assert "Expected Loss Curve on Holdout" in policy_md and "UNDER_REVIEW" in policy_md

    logged = SimpleNamespace(dicts={}, texts={}, metrics={}, tags={})
    fake_mlflow = SimpleNamespace(
        log_dict=lambda d, p: logged.dicts.update({p: d}),
        log_text=lambda t, p: logged.texts.update({p: t}),
        log_metric=lambda k, v: logged.metrics.update({k: v}),
        set_tags=lambda d: logged.tags.update(d),
    )
    fairness.log_to_mlflow(fake_mlflow, report, card, policy_md)
    assert "validation/fairness.json" in logged.dicts
    assert set(logged.texts) == {"model_card.md", "threshold_policy.md"}
    assert "val_dir_gender" in logged.metrics and "fairness_review_required" in logged.tags
