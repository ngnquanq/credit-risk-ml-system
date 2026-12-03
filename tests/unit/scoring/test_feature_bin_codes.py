"""Decision-time bin codes (scoring) agree with the monitoring baseline's own binning (validation.bins)."""

import numpy as np
import pandas as pd

from scoring.feature_bins import bin_codes
from validation import bins


def _spec():
    rng = np.random.default_rng(1)
    frame = pd.DataFrame({
        "AMT": np.where(rng.random(500) < 0.1, np.nan, rng.gamma(2.0, 1000.0, 500)),
        "KIND": rng.choice(["a", "b", "c", None], 500),
        "N": rng.integers(0, 4, 500).astype(float),
    })
    return frame, bins.feature_bins(frame, ["AMT", "KIND", "N"], categorical=["KIND"])


def test_codes_match_the_baseline_binning_for_every_value():
    frame, spec = _spec()
    for name, feature in spec["features"].items():
        size = len(feature["expected_share"])
        counts = [0] * size
        for value in frame[name]:
            counts[bin_codes({name: None if pd.isna(value) else value}, {"features": {name: feature}})[name]] += 1
        assert [c / len(frame) for c in counts] == bins.actual_shares(feature, frame[name]), name


def test_unseen_category_and_unparseable_number_get_the_last_and_missing_bins():
    _, spec = _spec()
    codes = bin_codes({"AMT": "not a number", "KIND": "zzz", "N": 2.0}, spec)
    assert codes["AMT"] == len(spec["features"]["AMT"]["edges"]) + 1
    assert codes["KIND"] == len(spec["features"]["KIND"]["categories"])


def test_no_feature_bins_gives_no_codes():
    assert bin_codes({"A": 1}, None) is None
