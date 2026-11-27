"""Scoring settings."""

import os
from unittest.mock import patch

from scoring.config import ScoringSettings


def make(**env):
    with patch.dict(os.environ, env, clear=False):
        return ScoringSettings()


def test_defaults():
    s = make()
    assert (s.approve_below, s.reject_above) == (0.25, 0.35)
    assert s.triton_url == "triton.model-serving.svc.cluster.local:8001"
    assert s.triton_timeout_ms == 300 and s.triton_model == "credit_risk"
    assert s.routing_path == "/etc/scoring/routing/routing.json" and s.routing_poll_seconds == 5.0
    assert s.bundle_bucket == "model-bundles" and s.bundle_prefix == "credit_risk"


def test_bands_and_timeouts_from_env():
    s = make(SCORING_APPROVE_BELOW="0.2", SCORING_REJECT_ABOVE="0.4", SCORING_TRITON_TIMEOUT_MS="150")
    assert (s.approve_below, s.reject_above, s.triton_timeout_ms) == (0.2, 0.4, 150)
