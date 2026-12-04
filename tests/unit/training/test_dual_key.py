"""ADR-0026: promotion to champion needs two different people, neither the run's author."""

import json
from types import SimpleNamespace

import pytest

from promoter.config import Settings
from promoter.mlflow_source import MlflowSource
from validation import gate, signoff

GOOD = {"val_auc": 0.76, "val_mean_pred": 0.081, "val_observed_rate": 0.080}
STAMP = "@2026-12-01T00:00:00Z"


def tags(dev="owner", val="validator", **extra):
    t = {"validation.approved": "true", "registry.version": "7", "run.mlflow.user": "trainer"}
    if dev:
        t.update({"signoff.development": "approved" + STAMP, "signoff.development.by": dev})
    if val:
        t.update({"signoff.model_validation": "approved" + STAMP, "signoff.model_validation.by": val})
    t.update(extra)
    return t


def reasons_of(t, thresholds=None):
    ok, reasons = gate.champion_ready(t, GOOD, thresholds)
    return ok, " | ".join(reasons)


def test_both_keys_from_two_other_people_are_accepted():
    assert reasons_of(tags()) == (True, "")


@pytest.mark.parametrize("missing", ["dev", "val"])
def test_one_missing_key_is_refused(missing):
    ok, text = reasons_of(tags(**{missing: None}))
    assert not ok and "signoff_missing" in text


def test_signoff_without_a_named_signer_is_refused():
    t = tags()
    del t["signoff.model_validation.by"]
    ok, text = reasons_of(t)
    assert not ok and "signoff_unsigned" in text


def test_a_rejected_signoff_is_not_a_key():
    ok, text = reasons_of(tags(**{"signoff.model_validation": "rejected" + STAMP}))
    assert not ok and "signoff_missing" in text


def test_same_signer_twice_is_refused_case_insensitively():
    ok, text = reasons_of(tags(dev="Alice", val=" alice "))
    assert not ok and "signers_not_distinct" in text


@pytest.mark.parametrize("author_tag", ["run.mlflow.user", "run.trained_by"])
@pytest.mark.parametrize("stage_arg", ["dev", "val"])
def test_the_runs_author_cannot_sign(author_tag, stage_arg):
    ok, text = reasons_of(tags(**{author_tag: "mallory", stage_arg: "Mallory"}))
    assert not ok and "author_signed" in text


def test_risk_management_key_is_required_only_with_a_policy_change():
    assert reasons_of(tags())[0]
    ok, text = reasons_of(tags(**{"policy.change": "true"}))
    assert not ok and "signoff.risk_management" in text
    full = tags(**{"policy.change": "true", "signoff.risk_management": "approved" + STAMP,
                   "signoff.risk_management.by": "risk-lead"})
    assert reasons_of(full)[0]
    clash = dict(full, **{"signoff.risk_management.by": "owner"})
    assert "signers_not_distinct" in reasons_of(clash)[1]


def test_version_1_is_grandfathered_and_the_flag_can_be_switched_off():
    legacy = {"validation.approved": "true", "registry.version": "1"}
    assert reasons_of(legacy)[0]
    assert not reasons_of(dict(legacy, **{"registry.version": "2"}))[0]
    assert reasons_of({"validation.approved": "true"}, gate.Thresholds(require_dual_key=False))[0]


def test_other_gate_rules_still_apply_with_both_keys():
    ok, reasons = gate.champion_ready(tags(), {**GOOD, "val_auc": 0.5})
    assert not ok and reasons[0].startswith("auc_below_min")


def test_thresholds_from_env_and_settings(monkeypatch):
    t = gate.Thresholds.from_env({"VALIDATION_REQUIRE_DUAL_KEY": "false", "VALIDATION_GRANDFATHERED_VERSIONS": "1, 2"})
    assert t.require_dual_key is False and t.grandfathered_versions == ("1", "2")
    with pytest.raises(ValueError):
        gate.Thresholds.from_env({"VALIDATION_REQUIRE_DUAL_KEY": "maybe"})
    monkeypatch.setenv("VALIDATION_GRANDFATHERED_VERSIONS", "1,3")
    monkeypatch.setenv("VALIDATION_REQUIRE_DUAL_KEY", "true")
    s = Settings.from_env()
    assert s.validation_thresholds["grandfathered_versions"] == ("1", "3")
    assert gate.Thresholds.from_mapping(s.validation_thresholds).require_dual_key is True


def test_challenger_path_never_calls_the_gate():
    # The reconciler only gates a new champion (promoter/reconcile.py step 0); a challenger needs no sign-off.
    import inspect

    from promoter import reconcile

    src = inspect.getsource(reconcile.Reconciler._reconcile)
    assert "current.champion != champion.version" in src and "self.gate(" in src
    assert src.count("self.gate(") == 1


def test_the_promoter_source_carries_the_run_author_into_the_gate_tags():
    class Client:
        def get_model_version_by_alias(self, name, alias):
            return SimpleNamespace(version="7", run_id="r", tags={"signoff.development.by": "owner"})

        def get_run(self, run_id):
            return SimpleNamespace(data=SimpleNamespace(tags={"mlflow.user": "trainer", "trained_by": "ci"}, metrics={}))

    v = MlflowSource("m", client=Client())._alias("champion")
    assert v.tags["run.mlflow.user"] == "trainer" and v.tags["run.trained_by"] == "ci"
    assert v.tags["signoff.development.by"] == "owner"


class FakeMlflow:
    def __init__(self, version_tags=None, run_tags=None):
        self.tags = dict(version_tags or {})
        self.run_tags = {"mlflow.user": "trainer", **(run_tags or {})}

    def get_model_version(self, model, version):
        return SimpleNamespace(run_id="r", tags=dict(self.tags))

    def get_run(self, run_id):
        return SimpleNamespace(data=SimpleNamespace(tags=self.run_tags))

    def set_model_version_tag(self, model, version, key, value):
        self.tags[key] = value


def test_cli_writes_signer_and_timestamp_and_emits_an_audit_event(capsys):
    c = FakeMlflow()
    code = signoff.main(["--version", "7", "--stage", "model_validation", "--by", "validator"], client=c)
    event = json.loads(capsys.readouterr().out)
    assert code == 0 and event["event"] == "model.signoff_recorded" and event["by"] == "validator"
    assert c.tags["signoff.model_validation.by"] == "validator"
    assert c.tags["signoff.model_validation"].startswith("approved@20") and c.tags["signoff.model_validation"].endswith("Z")
    t = {**c.tags, "registry.version": "7", "validation.approved": "true"}
    t.update({"signoff.development": "approved" + STAMP, "signoff.development.by": "owner"})
    assert gate.champion_ready(t, GOOD)[0]  # what the CLI writes is what the gate reads


def test_cli_refuses_a_second_signature_on_the_same_stage(capsys):
    c = FakeMlflow({"signoff.model_validation": "approved" + STAMP})
    assert signoff.main(["--version", "7", "--stage", "model_validation", "--by", "x"], client=c) == 1
    assert "already recorded" in json.loads(capsys.readouterr().out)["reason"]
    assert "signoff.model_validation.by" not in c.tags


def test_cli_refuses_the_author_and_a_repeat_signer(capsys):
    c = FakeMlflow({"signoff.development.by": "owner", "signoff.development": "approved" + STAMP})
    assert signoff.main(["--version", "7", "--stage", "model_validation", "--by", "Trainer"], client=c) == 1
    assert signoff.main(["--version", "7", "--stage", "model_validation", "--by", "OWNER"], client=c) == 1
    reasons = [json.loads(line)["reason"] for line in capsys.readouterr().out.splitlines()]
    assert "author" in reasons[0] and "different people" in reasons[1]
    assert not any(k.startswith("signoff.model_validation") for k in c.tags)


def test_signoff_audit_events_chain_compatible_with_e13_verifier(capsys):
    from datetime import datetime, timezone
    from audit.chain import verify_chain

    stored_rows: list[tuple[int, bytes, bytes, dict]] = []

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            if "SELECT hash FROM audit_event" in sql:
                self._last = (stored_rows[-1][2],) if stored_rows else None
            elif "INSERT INTO audit_event" in sql:
                (ts, sub, realm, roles, action, rtype, rid, outcome, trace_id, details_json, prev_h, row_h) = params
                record = {
                    "occurred_at": ts.astimezone(timezone.utc).isoformat(),
                    "actor_sub": sub,
                    "actor_realm": realm,
                    "actor_roles": list(roles),
                    "action": action,
                    "resource_type": rtype,
                    "resource_id": rid,
                    "outcome": outcome,
                    "trace_id": trace_id,
                    "details": json.loads(details_json),
                }
                stored_rows.append((len(stored_rows) + 1, bytes(prev_h), bytes(row_h), record))

        def fetchone(self):
            return getattr(self, "_last", None)

    class FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return FakeCursor()

    def sink(ev):
        signoff.append_audit_event("postgresql://audit/test", ev, connect=lambda _dsn: FakeConn())

    c = FakeMlflow()
    assert signoff.main(["--version", "7", "--stage", "development", "--by", "owner"], client=c, audit_sink=sink) == 0
    assert signoff.main(["--version", "7", "--stage", "model_validation", "--by", "owner"], client=c, audit_sink=sink) == 1
    assert signoff.main(["--version", "7", "--stage", "model_validation", "--by", "validator"], client=c, audit_sink=sink) == 0
    _ = capsys.readouterr()

    assert len(stored_rows) == 3
    assert [r[3]["outcome"] for r in stored_rows] == ["allowed", "denied", "allowed"]
    assert [r[3]["action"] for r in stored_rows] == [
        "model.signoff_recorded",
        "model.signoff_refused",
        "model.signoff_recorded",
    ]
    assert verify_chain(stored_rows) is None
