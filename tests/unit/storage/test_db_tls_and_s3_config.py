"""Postgres TLS options and the shared S3 client settings."""

import ssl
import sys
from pathlib import Path

import pytest
from core.dbtls import connect_args, ssl_context

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "libs"))
from awsconfig import resolve_region, s3_client  # noqa: E402


def test_disable_is_empty():
    assert connect_args("disable") == {}


def test_require_encrypts_without_verifying():
    ctx = ssl_context("require")
    assert ctx.verify_mode == ssl.CERT_NONE and not ctx.check_hostname
    assert "ssl" in connect_args("require")


def test_verify_full_verifies_chain_and_host():
    ctx = ssl_context("verify-full")
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname


def test_verify_full_with_ca_file_missing_fails_loudly(tmp_path):
    with pytest.raises(OSError):
        ssl_context("verify-full", str(tmp_path / "missing.pem"))


def test_unknown_mode_rejected():
    with pytest.raises(ValueError):
        ssl_context("prefer")


def test_settings_default_keeps_dev_behaviour(monkeypatch):
    monkeypatch.delenv("APP_OPS_DB_SSLMODE", raising=False)
    monkeypatch.delenv("OPS_DB_SSLMODE", raising=False)
    from core.config import Settings

    s = Settings(_env_file=None)
    assert s.ops_db_sslmode == "disable" and s.pii_key_provider == "local"
    monkeypatch.setenv("APP_OPS_DB_SSLMODE", "verify-full")
    assert Settings(_env_file=None).ops_db_sslmode == "verify-full"


def test_s3_client_pins_signing_addressing_and_region(monkeypatch):
    for var in ("AWS_DEFAULT_REGION", "AWS_REGION"):
        monkeypatch.delenv(var, raising=False)
    client = s3_client(endpoint_url="https://s3.example:9000", access_key_id="a", secret_access_key="b")
    meta = client.meta
    assert meta.config.signature_version == "s3v4"
    assert meta.config.s3["addressing_style"] == "path"
    assert meta.region_name == "us-east-1"
    assert meta.endpoint_url == "https://s3.example:9000"


def test_region_comes_from_argument_then_environment(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-southeast-2")
    assert resolve_region(None) == "ap-southeast-2"
    assert resolve_region("eu-west-1") == "eu-west-1"
    assert s3_client(region="eu-west-1").meta.region_name == "eu-west-1"


def test_endpoint_unset_means_real_aws(monkeypatch):
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    assert s3_client().meta.endpoint_url.endswith("amazonaws.com")
