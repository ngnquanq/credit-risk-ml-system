"""Score PSI and CSI cover only eligible decisions (full input coverage or a thick bureau file)."""

import numpy as np
import pytest

from monitoring import events, publish, report as rep
from validation import bins

rng = np.random.default_rng(11)
SCORE_SPEC = bins.score_bins(rng.beta(2, 20, 10_000))


def make(n, *, segment=None, coverage=None, start=0, scores=None, status="approved"):
    out = []
    for i in range(n):
        raw = {"event_id": f"e{start + i}", "sk_id_curr": str(start + i), "band": "APPROVE", "status": status,
               "model_version": "7"}
        if scores is not None:
            raw["probability"] = float(scores[i])
        if segment is not None:
            raw["bureau_segment"] = segment
        if coverage is not None:
            raw["feature_coverage"] = coverage
        out.append(events.parse_event(raw))
    return out


def build(evts, min_events=100):
    return rep.build_report(evts, model_version="7", score_spec=SCORE_SPEC, feature_spec=None, min_events=min_events)


def test_parse_reads_segment_and_coverage_and_ignores_garbage():
    e = events.parse_event({"bureau_segment": "thin", "feature_coverage": 0.4})
    assert (e.bureau_segment, e.feature_coverage) == ("thin", 0.4)
    e = events.parse_event({"bureau_segment": "gold", "feature_coverage": 7})
    assert (e.bureau_segment, e.feature_coverage) == (None, None)


@pytest.mark.parametrize("segment,coverage,expected", [
    (None, None, True),        # before the file rules existed
    ("thick", 0.7, True),      # thick file, a few inputs missing
    ("thin", 1.0, True),       # nothing missing
    ("thin", 0.5, False), ("no_hit", 0.5, False), (None, 0.9, False), ("thick", None, True),
])
def test_eligibility(segment, coverage, expected):
    assert rep.eligible(events.parse_event({"bureau_segment": segment, "feature_coverage": coverage})) is expected


def test_psi_uses_eligible_events_only():
    shifted = np.full(300, 0.9)  # the thin files, all in the top bin if they were scored (they carry no score in practice)
    thick = rng.beta(2, 20, 3000)
    evts = make(3000, segment="thick", coverage=0.8, scores=thick) + make(300, segment="thin", coverage=0.5, start=5000, scores=shifted)
    with_filter = build(evts)["score_psi"]
    only_thick = build(evts[:3000])["score_psi"]
    assert with_filter["n"] == 3000 and with_filter["psi"] == pytest.approx(only_thick["psi"])


def test_no_eligible_events_means_insufficient_data_not_a_psi():
    report = build(make(500, segment="no_hit", coverage=0.2))
    assert report["score_psi"]["status"] == rep.INSUFFICIENT and report["score_psi"]["n"] == 0


def test_coverage_section_publishes_the_mix():
    evts = (make(6, segment="thick", coverage=1.0, scores=[0.1] * 6) + make(3, segment="thin", coverage=0.5, start=10)
            + make(1, segment="no_hit", coverage=0.1, start=20))
    section = build(evts, min_events=1)["coverage"]
    assert section["events"] == 10 and section["eligible"] == 6 and section["eligible_share"] == 0.6
    assert section["segment_share"] == {"thick": 0.6, "thin": 0.3, "no_hit": 0.1}
    assert section["mean_feature_coverage"] == pytest.approx((6 * 1.0 + 3 * 0.5 + 0.1) / 10)


def test_summary_row_gets_the_appended_columns():
    evts = make(8, segment="thick", coverage=1.0, scores=[0.1] * 8) + make(2, segment="thin", coverage=0.5, start=10)
    row = publish.summary_row(build(evts, min_events=1))
    assert row["eligible_share"] == 0.8 and row["segment_thick_share"] == 0.8
    assert row["segment_thin_share"] == 0.2 and row["segment_no_hit_share"] == 0.0
    assert row["mean_feature_coverage"] == pytest.approx(0.9)


def test_events_without_the_fields_publish_empty_mix_and_full_eligibility():
    row = publish.summary_row(build(make(5, scores=[0.2] * 5), min_events=1))
    assert row["eligible_share"] == 1.0 and row["mean_feature_coverage"] is None
    assert row["segment_thick_share"] is None
