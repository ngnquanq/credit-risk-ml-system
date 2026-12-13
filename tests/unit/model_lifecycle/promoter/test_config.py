"""Promoter validation settings follow the documented environment precedence."""

import json

import pytest

from promoter.config import Settings
from promoter import main as promoter_main


VALIDATION_ENV = (
    "VALIDATION_THRESHOLDS",
    "VALIDATION_MIN_AUC",
    "VALIDATION_MAX_CALIBRATION_GAP",
    "VALIDATION_REQUIRE_APPROVAL",
    "VALIDATION_REQUIRE_DUAL_KEY",
    "VALIDATION_GRANDFATHERED_VERSIONS",
    "LINEAGE_ENFORCEMENT",
)


@pytest.fixture(autouse=True)
def clean_validation_environment(monkeypatch):
    for name in VALIDATION_ENV:
        monkeypatch.delenv(name, raising=False)


def test_direct_validation_environment_overrides_json_mapping(monkeypatch):
    monkeypatch.setenv(
        "VALIDATION_THRESHOLDS",
        json.dumps({"min_auc": 0.81, "max_calibration_gap": 0.04, "require_approval": True}),
    )
    monkeypatch.setenv("VALIDATION_MIN_AUC", "0.88")
    monkeypatch.setenv("VALIDATION_REQUIRE_APPROVAL", "false")

    assert Settings.from_env().validation_thresholds == {
        "min_auc": 0.88,
        "max_calibration_gap": 0.04,
        "require_approval": False,
        "approved_tag": "validation.approved",
        "require_model_checks": False,
        "require_dual_key": True,
        "grandfathered_versions": ("1",),
        "max_auc_regression": None,
    }


def test_json_mapping_overrides_defaults_when_direct_environment_is_absent(monkeypatch):
    monkeypatch.setenv("VALIDATION_THRESHOLDS", '{"min_auc": 0.75}')

    thresholds = Settings.from_env().validation_thresholds
    assert thresholds["min_auc"] == 0.75
    assert thresholds["max_calibration_gap"] == 0.02
    assert thresholds["require_approval"] is True


def test_lineage_enforcement_is_explicit_and_strict(monkeypatch):
    assert Settings.from_env().strict_lineage is False
    monkeypatch.setenv("LINEAGE_ENFORCEMENT", "true")
    assert Settings.from_env().strict_lineage is True


def test_invalid_lineage_enforcement_fails_closed(monkeypatch):
    monkeypatch.setenv("LINEAGE_ENFORCEMENT", "yes")
    with pytest.raises(ValueError, match="LINEAGE_ENFORCEMENT"):
        Settings.from_env()


@pytest.mark.parametrize(
    "name,value",
    [
        ("VALIDATION_THRESHOLDS", "[]"),
        ("VALIDATION_THRESHOLDS", "not-json"),
        ("VALIDATION_THRESHOLDS", '{"unknown": 1}'),
        ("VALIDATION_THRESHOLDS", '{"min_auc": 1.5}'),
        ("VALIDATION_MIN_AUC", "not-a-number"),
        ("VALIDATION_MAX_CALIBRATION_GAP", "NaN"),
        ("VALIDATION_REQUIRE_APPROVAL", "sometimes"),
    ],
)
def test_invalid_validation_configuration_fails_during_settings_load(monkeypatch, name, value):
    monkeypatch.setenv(name, value)

    with pytest.raises(ValueError):
        Settings.from_env()


def test_entrypoint_rejects_invalid_thresholds_before_building_reconciler(monkeypatch):
    monkeypatch.setenv("VALIDATION_MIN_AUC", "invalid")
    monkeypatch.setattr(promoter_main, "configure_logging", lambda **kwargs: None)
    monkeypatch.setattr(
        promoter_main,
        "build",
        lambda settings: pytest.fail("reconciler was built with invalid configuration"),
    )

    with pytest.raises(ValueError, match="VALIDATION_MIN_AUC"):
        promoter_main.main(["--once"])


def test_auc_regression_tolerance_is_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("VALIDATION_MAX_AUC_REGRESSION", "0.01")
    assert Settings.from_env().validation_thresholds["max_auc_regression"] == 0.01
