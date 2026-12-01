from pathlib import Path

import pytest

from reporting_publish import thresholds

FILE = Path(__file__).resolve().parents[4] / "services" / "model-lifecycle" / "reporting-publish" / "thresholds.yaml"


def test_shipped_file_has_the_agreed_values_and_marks_the_rest_proposed():
    rows = {r["measure"]: r for r in thresholds.load(FILE)}
    assert (rows["score_psi"]["investigate"], rows["score_psi"]["act"]) == (0.10, 0.25)
    assert (rows["csi"]["investigate"], rows["csi"]["act"]) == (0.10, 0.25)
    assert (rows["low_side_override_rate"]["investigate"], rows["low_side_override_rate"]["act"]) == (0.03, 0.05)
    assert (rows["scoring_unavailable_rate"]["investigate"], rows["scoring_unavailable_rate"]["act"]) == (0.005, 0.02)
    for measure in ("csi", "low_side_override_rate", "scoring_unavailable_rate"):
        assert rows[measure]["agreed_by"] == "proposed" and rows[measure]["agreed_at"] is None
    assert rows["score_psi"]["agreed_at"] == "2026-12-01 00:00:00"


GOOD = {"measure": "m", "investigate": 0.1, "act": 0.2, "agreed_by": "proposed", "agreed_at": None}


@pytest.mark.parametrize("change", [
    {"investigate": 0.3}, {"act": float("nan")}, {"investigate": -1}, {"agreed_by": " "},
    {"agreed_at": "2026-01-01 00:00:00"}, {"measure": ""},
])
def test_invalid_entries_are_rejected(change):
    with pytest.raises(thresholds.ThresholdError):
        thresholds.parse({"thresholds": [{**GOOD, **change}]})


def test_duplicates_unknown_keys_and_empty_list_are_rejected():
    with pytest.raises(thresholds.ThresholdError):
        thresholds.parse({"thresholds": [GOOD, GOOD]})
    with pytest.raises(thresholds.ThresholdError):
        thresholds.parse({"thresholds": [{**GOOD, "extra": 1}]})
    with pytest.raises(thresholds.ThresholdError):
        thresholds.parse({"thresholds": []})
