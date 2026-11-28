"""FLINK_SCAN_STARTUP_MODE: default, override and invalid value."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "services/stream-features/flink/jobs"))

from startup_mode import scan_startup_mode  # noqa: E402


def test_default_is_earliest(monkeypatch):
    monkeypatch.delenv("FLINK_SCAN_STARTUP_MODE", raising=False)
    assert scan_startup_mode() == "earliest-offset"


def test_empty_value_is_default(monkeypatch):
    monkeypatch.setenv("FLINK_SCAN_STARTUP_MODE", "")
    assert scan_startup_mode() == "earliest-offset"


def test_latest_override(monkeypatch):
    monkeypatch.setenv("FLINK_SCAN_STARTUP_MODE", "latest-offset")
    assert scan_startup_mode() == "latest-offset"


def test_invalid_value_fails_fast(monkeypatch):
    monkeypatch.setenv("FLINK_SCAN_STARTUP_MODE", "group-offsets")
    with pytest.raises(ValueError, match="FLINK_SCAN_STARTUP_MODE"):
        scan_startup_mode()
