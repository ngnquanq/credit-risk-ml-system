"""The versioned cutoff policy: loading, the refusal of an unsigned policy outside dev, and policy_version in the decision."""

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from scoring.policy import PolicyError, build_policy, load_policy_file, parse_policy, policy_from_file

REPO = Path(__file__).resolve().parents[3]
SHIPPED = REPO / "contracts" / "policy" / "credit_policy.yaml"

SIGNED = """policy_version: v2
approve_below: 0.20
reject_above: 0.30
effective_from: 2026-12-01
signed_off_by: Chief Risk Officer
signed_off_at: 2026-12-01T09:00:00Z
rationale: test
"""


def write(tmp_path, text):
    p = tmp_path / "policy.yaml"
    p.write_text(text, encoding="utf-8")
    return p


def settings(path, environment="dev", **kw):
    return SimpleNamespace(policy_file=str(path), environment=environment, approve_below=0.25, reject_above=0.35,
                           max_reason_codes=4, thin_file_review=True, coverage_floor=0.6, **kw)


def test_shipped_policy_is_the_baseline_and_unsigned():
    spec = load_policy_file(SHIPPED)
    assert (spec.approve_below, spec.reject_above) == (0.25, 0.35)
    assert not spec.signed and "proposed" in spec.signed_off_by and spec.effective_from == date(2026, 12, 1)


def test_dev_runs_an_unsigned_policy_and_stamps_every_decision_with_the_version():
    policy = policy_from_file(SHIPPED, environment="dev")
    for decision in (policy.decide(0.1), policy.decide(0.3, ["A"]), policy.decide(0.9, ["A"]), policy.decide_unavailable()):
        assert decision.to_event_fields()["policy_version"] == "2026-12-baseline"


@pytest.mark.parametrize("environment", ["staging", "prod", "production"])
def test_unsigned_policy_is_refused_outside_dev(environment):
    with pytest.raises(PolicyError, match="not signed off"):
        policy_from_file(SHIPPED, environment=environment)


def test_signed_policy_runs_in_prod_and_sets_the_bands(tmp_path):
    policy = policy_from_file(write(tmp_path, SIGNED), environment="prod", today=date(2026, 12, 2))
    assert policy.bands == {"approve_below": 0.2, "reject_above": 0.3} and policy.policy_version == "v2"
    assert policy.decide(0.25).status == "manual_review"


def test_signed_policy_not_yet_effective_is_refused_in_prod(tmp_path):
    with pytest.raises(PolicyError, match="not yet in force"):
        policy_from_file(write(tmp_path, SIGNED.replace("2026-12-01\nsigned", "2027-06-01\nsigned")), environment="prod", today=date(2026, 12, 2))


def test_a_signer_without_a_date_is_not_signed(tmp_path):
    assert not parse_policy({**load_policy_dict(SIGNED), "signed_off_at": None}).signed


def load_policy_dict(text):
    import yaml

    return yaml.safe_load(text)


@pytest.mark.parametrize("text, message", [
    (SIGNED.replace("approve_below: 0.20", "approve_below: 0.40"), "approve_below <= reject_above"),
    (SIGNED.replace("rationale: test\n", ""), "lacks"),
    (SIGNED.replace("policy_version: v2", "policy_version: ''"), "policy_version is empty"),
    ("- a list\n", "mapping"),
    ("a: [unclosed", "not valid YAML"),
])
def test_malformed_policy_is_refused(tmp_path, text, message):
    with pytest.raises(PolicyError, match=message):
        load_policy_file(write(tmp_path, text))


def test_missing_file_is_refused_in_prod_and_falls_back_in_dev(tmp_path):
    gone = tmp_path / "none.yaml"
    with pytest.raises(PolicyError, match="cannot be read"):
        build_policy(settings(gone, "prod"))
    fallback = build_policy(settings(gone, "dev"))
    assert fallback.bands == {"approve_below": 0.25, "reject_above": 0.35} and fallback.policy_version is None
    assert "policy_version" not in fallback.decide(0.1).to_event_fields()


def test_file_wins_over_the_environment_values(tmp_path):
    assert build_policy(settings(write(tmp_path, SIGNED), "prod")).bands["approve_below"] == 0.2


def test_production_preflight_uses_startup_sign_off_gate(tmp_path, capsys):
    from scoring.policy import main

    signed = write(tmp_path, SIGNED.replace("2026-12-01", "2020-12-01"))
    assert main([str(signed)]) == 0
    assert "Production policy v2 passed" in capsys.readouterr().out
    unsigned = write(tmp_path, signed.read_text().replace("2020-12-01T09:00:00Z", "null"))
    assert main([str(unsigned)]) == 1
    assert "is not signed off" in capsys.readouterr().err
