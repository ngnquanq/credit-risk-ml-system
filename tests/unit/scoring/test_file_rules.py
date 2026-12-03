"""File rules (ADR-0024): bureau segment, input coverage and the manual-review outcomes they cause."""

import pytest
from prometheus_client import REGISTRY

from scoring.coverage import assess_coverage, bureau_segment, bureau_trades, feature_group
from scoring.policy import FEATURES_INCOMPLETE, THIN_FILE, DecisionPolicy


def metric(name, **labels):
    return REGISTRY.get_sample_value(name, labels) or 0.0


# --- pure rules -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("trades,segment", [(None, None), (0, "no_hit"), (-3, "no_hit"), (1, "thin"), (2, "thick"), (40, "thick")])
def test_segment_rule_thin_is_fewer_than_two_trade_lines(trades, segment):
    assert bureau_segment(trades, 2) == segment


def test_segment_threshold_is_configurable():
    assert bureau_segment(4, 5) == "thin" and bureau_segment(5, 5) == "thick"


def test_trade_count_reading():
    assert bureau_trades({}, "BUREAU_TOTAL_COUNT") is None  # not fetched: unknown, not no_hit
    assert bureau_trades({"BUREAU_TOTAL_COUNT": None}, "BUREAU_TOTAL_COUNT") == 0  # fetched and empty
    assert bureau_trades({"BUREAU_TOTAL_COUNT": 3.0}, "BUREAU_TOTAL_COUNT") == 3
    assert bureau_trades({"BUREAU_TOTAL_COUNT": "x"}, "BUREAU_TOTAL_COUNT") is None


@pytest.mark.parametrize("name,group", [
    ("EXT_SOURCE_2", "external_scores"), ("BUREAU_ACTIVE_CREDIT_SUM", "bureau"), ("PREV_REFUSAL_RATE", "previous_application"),
    ("POS_LATEST_MONTH", "pos_cash"), ("AMT_CREDIT", "application"), ("NAME_INCOME_TYPE", "application"),
])
def test_feature_groups_come_from_the_names(name, group):
    assert feature_group(name) == group


def test_coverage_counts_values_and_names_groups_with_nothing():
    order = ["EXT_SOURCE_1", "EXT_SOURCE_2", "BUREAU_X", "PREV_A", "PREV_B", "AMT_CREDIT"]
    row = {"EXT_SOURCE_1": None, "EXT_SOURCE_2": 0.4, "BUREAU_X": None, "PREV_A": float("nan"), "PREV_B": None, "AMT_CREDIT": 10.0}
    cov = assess_coverage(row, order, returning_customer=True)
    assert (cov.present, cov.required, cov.ratio) == (2, 6, 0.3333)
    assert cov.missing_groups == ("bureau", "previous_application")  # external_scores has one value left


def _file(bureau_present: bool) -> tuple[dict, list[str]]:
    order = ["AMT_CREDIT", "AMT_INCOME", "EXT_SOURCE_1", "EXT_SOURCE_2", "BUREAU_X", "BUREAU_Y", "PREV_A", "PREV_B", "POS_A", "POS_B"]
    row = {n: (None if n.startswith(("PREV_", "POS_")) else 1.0) for n in order}
    if not bureau_present:
        row.update(BUREAU_X=None, BUREAU_Y=None)
    return row, order


def test_new_customer_with_a_full_bureau_file_passes_the_floor():
    row, order = _file(True)
    cov = assess_coverage(row, order)
    assert cov.ratio == 1.0 and cov.missing_groups == ()
    assert cov.ratio_all == 0.6  # raw share counts the history a new customer cannot have
    assert DecisionPolicy(coverage_floor=0.6).referral_reason("thick", cov.ratio) is None


def test_new_customer_with_the_bureau_missing_fails_the_floor():
    row, order = _file(False)
    cov = assess_coverage(row, order)
    assert (cov.present, cov.required, cov.ratio) == (4, 6, 0.6667) and cov.missing_groups == ("bureau",)
    row["EXT_SOURCE_1"] = row["EXT_SOURCE_2"] = None
    cov = assess_coverage(row, order)
    assert cov.ratio == 0.3333
    assert DecisionPolicy(coverage_floor=0.6).referral_reason("thick", cov.ratio) == FEATURES_INCOMPLETE


def test_returning_customer_counts_internal_history():
    row, order = _file(True)
    cov = assess_coverage(row, order, returning_customer=True)
    assert (cov.ratio, cov.missing_groups) == (0.6, ("pos_cash", "previous_application"))
    assert cov.ratio == cov.ratio_all


def test_coverage_of_a_full_row_is_one_with_no_missing_group():
    cov = assess_coverage({"A": 1.0, "B": "x"}, ["A", "B"])
    assert (cov.ratio, cov.missing_groups) == (1.0, ())


def test_policy_reasons():
    policy = DecisionPolicy(coverage_floor=0.6)
    assert policy.referral_reason("no_hit", 1.0) == THIN_FILE
    assert policy.referral_reason("thin", 1.0) == THIN_FILE
    assert policy.referral_reason("thin", 1.0, returning_customer=True) is None
    assert policy.referral_reason("thick", 0.59) == FEATURES_INCOMPLETE
    assert policy.referral_reason("thick", 0.6) is None
    assert policy.referral_reason(None, 1.0) is None  # unknown segment never triggers the thin-file rule
    assert policy.referral_reason("no_hit", 0.1) == THIN_FILE  # the more specific reason wins


def test_policy_rules_can_be_switched_off():
    assert DecisionPolicy(thin_file_review=False, coverage_floor=0.0).referral_reason("no_hit", 0.0) is None


# --- through the scoring app -------------------------------------------------------------------------------------

def with_segment(env, trades):
    """The registry resolves the trade-line count next to the model inputs, as FeastFeatureSource does."""
    original = env.features.resolve
    env.features.resolve = lambda bundle: {**original(bundle), "ext:bureau_total_count": "BUREAU_TOTAL_COUNT"}
    env.features.values["BUREAU_TOTAL_COUNT"] = trades


def test_thick_file_is_scored_and_carries_coverage_and_segment(env):
    env.route("7")
    env.triton.set("7", 0.1, [0.0, 0.0, 0.0])
    with_segment(env, 12.0)
    env.build()
    event = env.score().json()
    assert event["band"] == "APPROVE" and event["probability"] == 0.1
    assert (event["bureau_segment"], event["bureau_trades"]) == ("thick", 12)
    assert event["feature_coverage"] == 1.0 and event["missing_groups"] == []
    assert event["feature_coverage_all"] == 1.0


@pytest.mark.parametrize("trades,segment", [(0.0, "no_hit"), (None, "no_hit"), (1.0, "thin")])
def test_thin_or_missing_file_goes_to_review_without_a_score(env, trades, segment):
    env.route("7")
    env.triton.set("7", 0.05, [0.0, 0.0, 0.0])
    with_segment(env, trades)
    env.build()
    before = metric("scoring_file_referrals_total", reason="thin_file")
    event = env.score().json()
    assert (event["band"], event["status"], event["reasons"]) == ("UNDER_REVIEW", "manual_review", ["thin_file"])
    assert "probability" not in event and event["score"] is None
    assert event["bureau_segment"] == segment and env.triton.calls == []
    assert metric("scoring_file_referrals_total", reason="thin_file") == before + 1


def test_thin_file_of_a_returning_customer_is_scored(env):
    env.route("7")
    env.triton.set("7", 0.05, [0.0, 0.0, 0.0])
    with_segment(env, 1.0)
    env.build()
    event = env.client.post("/v1/score-by-id", json={"sk_id_curr": 1, "returning_customer": True}).json()
    assert event["band"] == "APPROVE" and event["bureau_segment"] == "thin"


def test_low_coverage_goes_to_review_with_the_missing_groups(env):
    env.route("7")
    env.triton.set("7", 0.05, [0.0, 0.0, 0.0])
    env.features.values.update({"EXT_SOURCE_1": None, "AMT_CREDIT": None})  # 1 of 3 inputs left
    env.build()
    before = metric("scoring_file_referrals_total", reason="features_incomplete")
    event = env.score().json()
    assert event["reasons"] == ["features_incomplete"] and event["status"] == "manual_review"
    assert event["feature_coverage"] == 0.3333
    assert event["missing_groups"] == ["external_scores"]
    assert metric("scoring_file_referrals_total", reason="features_incomplete") == before + 1


def test_unknown_segment_is_scored_and_not_labelled(env):
    env.route("7")
    env.triton.set("7", 0.1, [0.0, 0.0, 0.0])
    env.build()
    event = env.score().json()
    assert event["band"] == "APPROVE" and event["bureau_segment"] is None and "bureau_trades" not in event


def test_rules_off_by_settings(env):
    env.route("7")
    env.triton.set("7", 0.1, [0.0, 0.0, 0.0])
    env.settings.thin_file_review = False
    env.settings.coverage_floor = 0.0
    with_segment(env, 0.0)
    env.build()
    assert env.score().json()["band"] == "APPROVE"


def test_shadow_still_runs_when_a_file_rule_refers(env):
    env.route("7", "8")
    env.triton.set("7", 0.1, [0.0, 0.0, 0.0])
    env.triton.set("8", 0.2, [0.0, 0.0, 0.0])
    with_segment(env, 0.0)
    env.build()
    event = env.score().json()
    assert event["reasons"] == ["thin_file"] and event["shadow"]["version"] == "8"


def test_settings_defaults_are_on():
    from scoring.config import ScoringSettings

    s = ScoringSettings()
    assert (s.thin_file_review, s.thin_file_trades, s.coverage_floor, s.segment_feature) == (True, 2, 0.6, "BUREAU_TOTAL_COUNT")
