"""Redis TLS and AUTH for the Feast coordination client and the online store connection string."""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "services/feature-store/feast_repo"))

from redis_security import redis_client_options  # noqa: E402


def test_default_adds_nothing():
    assert redis_client_options({}) == {}
    assert redis_client_options({"FEAST_REDIS_SSL": "false", "FEAST_REDIS_PASSWORD": ""}) == {}


def test_tls_and_auth():
    env = {"FEAST_REDIS_SSL": "true", "FEAST_REDIS_CA_CERTS": "/etc/redis-ca/ca.crt", "FEAST_REDIS_PASSWORD": "pw"}
    assert redis_client_options(env) == {"ssl": True, "ssl_ca_certs": "/etc/redis-ca/ca.crt", "password": "pw"}


def test_tls_without_a_ca_uses_the_system_store():
    assert redis_client_options({"FEAST_REDIS_SSL": "1"}) == {"ssl": True}


def test_online_store_string_and_defaults_use_the_same_variables():
    store = (ROOT / "services/feature-store/deploy/feast-store-config.yaml").read_text()
    config = (ROOT / "services/feature-store/deploy/feast-configmap.yaml").read_text()
    names = set(re.findall(r"\$\{(FEAST_REDIS_[A-Z_]+)\}", store))
    assert names == {"FEAST_REDIS_SSL", "FEAST_REDIS_CA_CERTS", "FEAST_REDIS_PASSWORD"}
    # Feast leaves an unset ${VAR} as literal text, so each must have an off value in the ConfigMap.
    for name in names:
        assert re.search(rf'^\s+{name}: ""|^\s+{name}: "false"', config, re.M), name
    assert "password" not in config.lower().replace("feast_redis_password", "")
