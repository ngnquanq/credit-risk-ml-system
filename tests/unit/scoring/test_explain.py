"""Reason codes from contributions (E14). The SHAP explainer itself needs the scoring image."""

import json

import pytest

from scoring.explain import Explanation, ReasonMap, reason_codes_from_contributions
from feature_catalog.catalog import Catalog
from feature_catalog.export import reason_map

MAP = ReasonMap({
    "EXT_SOURCE_1": "EXT_SCORE_LOW",
    "EXT_SOURCE_2": "EXT_SCORE_LOW",
    "AMT_CREDIT": "CREDIT_AMOUNT_HIGH",
    "DAYS_EMPLOYED": "EMPLOYMENT_LENGTH_SHORT",
    "PREV_REFUSAL_RATE": "PREVIOUS_REFUSALS",
    "AMT_INCOME_TOTAL": "INCOME_LOW",
})


def test_contributions_are_grouped_by_code_and_ordered():
    contributions = {"EXT_SOURCE_1": 0.2, "EXT_SOURCE_2": 0.3, "AMT_CREDIT": 0.4, "DAYS_EMPLOYED": 0.1}
    assert reason_codes_from_contributions(contributions, MAP) == [
        "EXT_SCORE_LOW", "CREDIT_AMOUNT_HIGH", "EMPLOYMENT_LENGTH_SHORT"
    ]


def test_only_risk_raising_contributions_become_reasons():
    assert reason_codes_from_contributions({"AMT_CREDIT": -0.5, "DAYS_EMPLOYED": 0.01}, MAP) == ["EMPLOYMENT_LENGTH_SHORT"]


def test_unmapped_features_never_become_reasons_even_when_largest():
    contributions = {"NAME_INCOME_TYPE": 2.0, "DAYS_BIRTH": 1.5, "AMT_CREDIT": 0.1}
    assert reason_codes_from_contributions(contributions, MAP) == ["CREDIT_AMOUNT_HIGH"]


def test_at_most_four_reasons():
    contributions = {f: 1.0 + i for i, f in enumerate(MAP.codes)}
    assert len(reason_codes_from_contributions(contributions, MAP)) == 4


def test_generated_reason_map_excludes_protected_sensitive_and_proxy_features():
    generated = reason_map(Catalog.load())
    for feature in ("CODE_GENDER", "NAME_INCOME_TYPE", "DAYS_BIRTH", "NAME_FAMILY_STATUS", "CNT_CHILDREN"):
        assert feature not in generated
    assert generated["EXT_SOURCE_2"] == "EXT_SCORE_LOW"


def test_reason_map_loads_from_json(tmp_path):
    path = tmp_path / "reason_map.json"
    path.write_text(json.dumps({"AMT_CREDIT": "CREDIT_AMOUNT_HIGH"}))
    assert ReasonMap.load(path).codes == {"AMT_CREDIT": "CREDIT_AMOUNT_HIGH"}
    assert ReasonMap.load(tmp_path / "missing.json").codes == {}


def test_event_fields_are_rounded():
    fields = Explanation(-2.41, -0.8, {"AMT_CREDIT": 0.123456789}, ["CREDIT_AMOUNT_HIGH"], True).to_event_fields()
    assert fields["contributions"] == {"AMT_CREDIT": 0.123457}
    assert fields["explanation"] == {"base_value": -2.41, "margin": -0.8, "additive_ok": True}


def test_treeshap_row_becomes_reason_codes():
    from scoring.explain import explanation_from_treeshap, logit

    order = ["EXT_SOURCE_1", "AMT_CREDIT", "NAME_INCOME_TYPE"]
    row = [0.3, 0.5, 2.0]
    probability = 0.4
    row.append(logit(probability) - sum(row))
    explanation = explanation_from_treeshap(row, order, probability, MAP)
    assert explanation.additive_ok
    assert explanation.reason_codes == ["CREDIT_AMOUNT_HIGH", "EXT_SCORE_LOW"]
    assert explanation.base_value == pytest.approx(row[-1])
    assert explanation.margin == pytest.approx(logit(0.4))


def test_non_additive_treeshap_row_gives_no_reason_codes():
    from scoring.explain import explanation_from_treeshap

    explanation = explanation_from_treeshap([0.3, 0.5, 9.0], ["EXT_SOURCE_1", "AMT_CREDIT"], 0.4, MAP)
    assert not explanation.additive_ok and explanation.reason_codes == []


def test_treeshap_row_of_the_wrong_length_is_an_error():
    from scoring.explain import explanation_from_treeshap

    with pytest.raises(ValueError):
        explanation_from_treeshap([0.1, 0.2], ["EXT_SOURCE_1", "AMT_CREDIT"], 0.4, MAP)


def test_equal_totals_are_ordered_by_code_for_a_stable_result():
    contributions = {"AMT_CREDIT": 0.3, "DAYS_EMPLOYED": 0.3, "AMT_INCOME_TOTAL": 0.3}
    expected = ["CREDIT_AMOUNT_HIGH", "EMPLOYMENT_LENGTH_SHORT", "INCOME_LOW"]
    assert reason_codes_from_contributions(contributions, MAP) == expected
    assert reason_codes_from_contributions(dict(reversed(list(contributions.items()))), MAP) == expected
