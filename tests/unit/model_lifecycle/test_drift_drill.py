"""Drift drill: retraining circuit breaker, policy review package, alert routing and the SME message."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "services" / "warehouse-orchestration"))
from retraining_logic import (  # noqa: E402
    GRANDFATHERED,
    MIN_NEW_LABELS,
    build_policy_review_package,
    retraining_circuit_breaker,
    validate_snapshot_manifest,
)

ROUTING = ROOT / "platform/foundation/observability/monitoring/alert-routing"
RULES = ROOT / "platform/foundation/observability/monitoring/model-drift/rules.yaml"
spec = importlib.util.spec_from_file_location("drift_receiver", ROUTING / "receiver.py")
receiver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(receiver)

CHAMPION_SHA = "a" * 64
NEW_SHA = "b" * 64
TRAINED = "2026-11-01T00:00:00+00:00"


def _snapshot(**overrides):
    base = {"snapshot_id": "snap-new", "sha256": NEW_SHA, "created_at_utc": "2026-12-02T00:00:00+00:00",
            "new_labels": {"count": 250, "outcomes_through_utc": "2026-12-01T00:00:00Z", "drill_id": "drill-1"}}
    return {**base, **overrides}


CHAMPION = {"source_file_sha256": CHAMPION_SHA, "trained_at_utc": TRAINED}


def test_breaker_allows_new_labelled_data_marked_for_the_drill():
    decision = retraining_circuit_breaker(_snapshot(), CHAMPION)
    assert decision["allowed"] and decision["reasons"] == []
    assert decision["drill_id"] == "drill-1" and decision["new_label_count"] == 250


@pytest.mark.parametrize("change,reason", [
    ({"new_labels": None}, "does not declare new outcome labels"),
    ({"new_labels": {"count": MIN_NEW_LABELS - 1, "outcomes_through_utc": "2026-12-01T00:00:00Z"}}, "fewer than"),
    ({"sha256": CHAMPION_SHA}, "same checksum"),
    ({"created_at_utc": "2026-10-01T00:00:00+00:00"}, "not newer"),
    ({"new_labels": {"count": 500, "outcomes_through_utc": "2026-10-15T00:00:00Z"}}, "observed after the champion"),
    ({"new_labels": {"count": 500}}, "outcomes_through_utc"),
])
def test_breaker_blocks_without_new_labels_and_says_why(change, reason):
    decision = retraining_circuit_breaker(_snapshot(**change), CHAMPION)
    assert not decision["allowed"]
    assert any(reason in r for r in decision["reasons"]), decision["reasons"]


def test_breaker_blocks_when_champion_lineage_is_unknown():
    decision = retraining_circuit_breaker(_snapshot(), {"source_file_sha256": None, "trained_at_utc": None})
    assert not decision["allowed"] and len(decision["reasons"]) == 2


OLD_CHAMPION = {"source_file_sha256": None, "trained_at_utc": "2026-11-28T12:23:50+00:00"}


def test_grandfathered_champion_needs_only_declared_labels_after_its_training_time():
    small = _snapshot(new_labels={"count": 5, "outcomes_through_utc": "2026-12-01T00:00:00Z"})
    decision = retraining_circuit_breaker(small, OLD_CHAMPION)
    assert decision["allowed"] and decision["notes"] == [GRANDFATHERED]


@pytest.mark.parametrize("change,reason", [
    ({"new_labels": None}, "does not declare"),
    ({"new_labels": {"count": 0, "outcomes_through_utc": "2026-12-01T00:00:00Z"}}, "fewer than 1"),
    ({"new_labels": {"count": 9, "outcomes_through_utc": "2026-11-20T00:00:00Z"}}, "observed after"),
])
def test_grandfathered_champion_still_blocks_without_real_new_labels(change, reason):
    decision = retraining_circuit_breaker(_snapshot(**change), OLD_CHAMPION)
    assert not decision["allowed"] and any(reason in r for r in decision["reasons"])


def test_grandfathered_champion_refuses_a_recorded_checksum():
    champion = {**OLD_CHAMPION, "recorded_sha256": [NEW_SHA]}
    assert not retraining_circuit_breaker(_snapshot(), champion)["allowed"]


def test_champion_trained_after_lineage_became_mandatory_needs_its_checksum():
    decision = retraining_circuit_breaker(
        _snapshot(created_at_utc="2026-12-10T00:00:00+00:00"),
        {"source_file_sha256": None, "trained_at_utc": "2026-12-05T00:00:00+00:00"})
    assert not decision["allowed"] and GRANDFATHERED not in decision["notes"]
    assert any("mandatory" in r for r in decision["reasons"])


def test_manifest_keeps_the_declared_new_labels():
    body = {"schema_version": 1, "snapshot_id": "s1", "created_at_utc": "2026-12-02T00:00:00Z",
            "new_labels": {"count": 120, "outcomes_through_utc": "2026-12-01T00:00:00Z"},
            "tables": {"application_train": {"format": "csv", "key": "snapshots/s1/t.csv", "sha256": NEW_SHA,
                                             "bytes": 10, "row_count": 120}}}
    assert validate_snapshot_manifest(body)["new_labels"]["count"] == 120


NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)
WINDOWS = [(NOW - timedelta(days=2), 0.4), (NOW - timedelta(days=1), 0.5)]
RECOMMENDATION = [{"model_version": "1", "anchor": "current_policy", "approve_below": 0.25, "reject_above": 0.35}]


def test_policy_review_package_changes_no_cutoff_and_names_both_readers():
    package = build_policy_review_package("1", WINDOWS, [{"cutoff": 0.2}], RECOMMENDATION, now=NOW)
    assert package["notify"] == ["model_owner", "credit_risk_manager"]
    assert package["decision"]["status"] == "awaiting_human_review"
    assert "credit_policy.yaml" in package["decision"]["policy_change"]
    assert package["evidence"]["policy_recommendation"] == RECOMMENDATION
    again = build_policy_review_package("1", WINDOWS, [{"cutoff": 0.2}], RECOMMENDATION, now=NOW)
    assert again["package_sha256"] == package["package_sha256"] and again["package_id"] == package["package_id"]


def test_policy_review_package_needs_two_windows_and_a_recommendation():
    with pytest.raises(ValueError):
        build_policy_review_package("1", WINDOWS[:1], [], RECOMMENDATION, now=NOW)
    with pytest.raises(ValueError):
        build_policy_review_package("1", WINDOWS, [], [], now=NOW)


# --- Alertmanager routes, inhibition and receiver -------------------------------------------------------------------

CONFIG = yaml.safe_load((ROUTING / "alertmanager-config.yaml").read_text())["spec"]
EXPECTED_ROUTE = {
    "CreditRiskInputQuality": "data-engineering",
    "CreditRiskFeatureDrift": "model-owner",
    "CreditRiskScoreDrift": "model-owner-credit-risk",
    "CreditRiskChallengerDisagreement": "validation",
}


def test_every_signal_has_its_own_route_and_webhook():
    # Routes by owner and tier come after these (tests/unit/observability/test_alert_routing.py).
    routes = {r["matchers"][0]["value"]: r["receiver"] for r in CONFIG["route"]["routes"]
              if r["matchers"][0]["name"] == "alertname"}
    assert routes == {**EXPECTED_ROUTE, "ModelMonitoringDrift": "model-owner", "ModelMonitoringReportStale": "data-engineering",
                      "AlertPathHeartbeat": "watchdog"}
    assert CONFIG["route"]["receiver"] == "unrouted"
    assert not any(r["name"] == "unrouted" and "webhookConfigs" in r for r in CONFIG["receivers"])
    urls = {r["name"]: r["webhookConfigs"][0]["url"] for r in CONFIG["receivers"] if "webhookConfigs" in r}
    for receiver_name in set(routes.values()):
        assert urls[receiver_name].endswith(f":8080/{receiver_name}")
        assert receiver_name in receiver.QUEUES
    assert receiver.REQUIRED_QUEUE == EXPECTED_ROUTE


def test_input_defect_inhibits_every_other_model_alert_for_the_same_version():
    inhibited = {r["targetMatch"][0]["value"] for r in CONFIG["inhibitRules"]
                 if r["sourceMatch"][0]["value"] == "CreditRiskInputQuality"}
    assert inhibited == {"CreditRiskScoreDrift", "CreditRiskFeatureDrift", "CreditRiskChallengerDisagreement",
                         "ModelMonitoringDrift"}
    assert all(r["equal"] == ["model_version"] for r in CONFIG["inhibitRules"])


def test_every_routed_alert_exists_as_a_rule():
    rules = {r["alert"]: r for g in yaml.safe_load(RULES.read_text())["spec"]["groups"] for r in g["rules"]}
    assert set(EXPECTED_ROUTE) <= set(rules)
    for name in ("CreditRiskScoreDrift", "CreditRiskFeatureDrift"):
        for key in ("psi", "events", "approval_rate", "manual_review_rate", "top_csi", "direction"):
            assert key in rules[name]["annotations"], (name, key)


ALERT = {"status": "firing", "startsAt": "2026-12-03T01:00:00Z",
         "labels": {"alertname": "CreditRiskScoreDrift", "model_version": "1"},
         "annotations": {"summary": "s", "psi": "0.412", "events": "230", "approval_rate": "0.55",
                         "manual_review_rate": "0.30", "direction": "mean probability 0.2100",
                         "top_csi": "EXT_SOURCE_3=0.52 ", "runbook_url": "https://example/rb"}}


def test_sme_message_carries_every_required_field():
    message = receiver.handle("/model-owner-credit-risk", {"alerts": [ALERT]})[0]
    assert message["model"] == "1" and message["scored_events"] == "230"
    assert message["psi"]["value"] == "0.412" and "0.25" in message["psi"]["thresholds"]
    assert message["impact"] == {"approval_rate": "0.55", "manual_review_rate": "0.30"}
    assert message["top_drifting_characteristics"].startswith("EXT_SOURCE_3")
    assert message["window"]["from"] == "2026-12-03T01:00:00Z"
    assert "credit_policy.yaml" in message["actions"]
    assert message["dashboard"].startswith("http") and message["runbook"] == "https://example/rb"
    assert "routing_warning" not in message


def test_sme_message_reports_missing_values_as_unavailable_and_flags_a_wrong_queue():
    bare = {"status": "firing", "labels": {"alertname": "CreditRiskScoreDrift", "model_version": "1"}}
    message = receiver.handle("/validation", {"alerts": [bare]})[0]
    assert message["psi"]["value"] == "unavailable" and "routing_warning" in message
    assert json.dumps(message)  # serialisable for the log line


def test_unknown_queue_is_refused():
    with pytest.raises(KeyError):
        receiver.handle("/nowhere", {"alerts": [ALERT]})


def test_airflow_bridge_replays_stable_id_and_filters_resolved(monkeypatch, tmp_path):
    from urllib.error import HTTPError

    credential = tmp_path / "auth"
    credential.write_text("Bearer test")
    monkeypatch.setattr(receiver, "open", lambda *args, **kwargs: credential.open(), raising=False)
    monkeypatch.setenv("DRIFT_AIRFLOW_URL", "https://airflow.example.test")
    requests = []

    def duplicate(request, timeout):
        requests.append(json.loads(request.data))
        raise HTTPError(request.full_url, 409, "duplicate", {}, None)

    monkeypatch.setattr(receiver, "urlopen", duplicate)
    alert = {
        "status": "firing",
        "fingerprint": "abc",
        "startsAt": "2026-12-02T00:00:00Z",
        "labels": {"alertname": "CreditRiskScoreDrift", "model_version": "1"},
    }
    payload = {"status": "firing", "alerts": [alert]}
    queue = "model-owner-credit-risk"
    receiver.submit_score_drift(queue, payload)
    receiver.submit_score_drift(queue, payload)
    assert requests[0] == requests[1]
    receiver.submit_score_drift(queue, {**payload, "status": "resolved"})
    receiver.submit_score_drift("model-owner", payload)
    assert len(requests) == 2
    alert["annotations"] = {"evidence_revision": "second-window"}
    receiver.submit_score_drift(queue, payload)
    assert requests[2]["dag_run_id"] != requests[0]["dag_run_id"]


def test_candidate_submission_is_serialised_by_a_named_advisory_lock():
    source = (ROOT / "services/warehouse-orchestration/dags/evaluate_credit_retraining.py").read_text()
    assert "pg_advisory_lock(hashtext" in source and "with _submission_lock(run_name):" in source
    assert source.index("with _submission_lock(run_name):") < source.index("input=json.dumps({\"run_name\"")
