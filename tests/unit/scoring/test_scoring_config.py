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


def _yaml(**env):
    from types import SimpleNamespace

    from scoring.features import _feature_store_yaml

    settings = SimpleNamespace(
        feast_project="hc", feast_registry_uri="s3://r/registry.db", feast_provider="local", feast_redis_url="feast-redis:6379"
    )
    return _feature_store_yaml(settings, env)


def test_feature_store_yaml_default_connection_string_is_unchanged():
    assert "  connection_string: feast-redis:6379\n" in _yaml()
    assert "  connection_string: feast-redis:6379\n" in _yaml(FEAST_REDIS_SSL="false", FEAST_REDIS_CA_CERTS="", FEAST_REDIS_PASSWORD="")


def test_feature_store_yaml_adds_tls_and_auth_when_set():
    text = _yaml(FEAST_REDIS_SSL="true", FEAST_REDIS_CA_CERTS="/etc/redis-ca/ca.crt", FEAST_REDIS_PASSWORD="s3cret")
    assert "connection_string: feast-redis:6379,ssl=true,ssl_ca_certs=/etc/redis-ca/ca.crt,password=${FEAST_REDIS_PASSWORD}\n" in text
    assert "s3cret" not in text
