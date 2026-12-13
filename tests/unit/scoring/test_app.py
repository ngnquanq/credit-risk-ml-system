"""The scoring endpoints end to end with a fake Triton and fake Feast (no network)."""

import json

import numpy as np
import pytest
from prometheus_client import REGISTRY

from scoring.triton import TritonError

from scoring_support import additive_shap


def metric(name, **labels):
    return REGISTRY.get_sample_value(name, labels) or 0.0


def test_champion_decides_and_event_keeps_every_field(env):
    env.route("7")
    env.triton.set("7", 0.5, [0.4, 0.1, 0.0])
    client = env.build()
    resp = client.post("/v1/score-by-id", json={"sk_id_curr": 100001}, headers={"ce-id": "evt-1"})
    assert resp.status_code == 200
    event = resp.json()
    assert event["event_id"] == "evt-1"
    assert event["sk_id_curr"] == "100001"
    assert (event["band"], event["status"]) == ("REJECT", "rejected")
    assert event["probability"] == 0.5 and event["score"] == 0.5
    assert event["reasons"] == ["score_band"]
    assert event["reason_codes"] == ["EXT_SCORE_LOW", "CREDIT_AMOUNT_HIGH"]
    assert event["bands"] == {"approve_below": 0.25, "reject_above": 0.35}
    assert event["model"] == "credit_risk_model" and event["model_version"] == "7"
    assert event["feature_set_sha256"] == "fs-sha"
    assert event["decided_at"].endswith("Z")
    assert set(event["contributions"]) == {"EXT_SOURCE_1", "AMT_CREDIT", "CODE_X"}
    assert event["explanation"]["additive_ok"] is True
    assert event["shadow"] is None


def test_legacy_routing_without_roles_uses_default_triton_model_and_bundle(env):
    env.route("7")
    env.triton.set("7", 0.1, [0, 0, 0])
    env.build()
    env.score()
    call = env.triton.calls[0]
    assert call["model"] == "credit_risk"
    assert call["version"] == "7"
    assert ("7", "manifest.json") in env.store.reads
    assert call["timeout_s"] == pytest.approx(0.3)
    assert call["matrix"].shape == (1, 3) and call["matrix"].dtype == np.float32


def test_mixed_width_roles_use_their_own_triton_models_and_bundles(env):
    legacy_uri = "s3://model-bundles/credit_risk/7"
    new_uri = "s3://candidate-bundles/new-feature-set/8"
    env.route("7", "8", manifests={
        "7": env.store.put_bundle(legacy_uri),
        "8": env.store.put_bundle(new_uri, feature_set="new-set", features=["EXT_SOURCE_1", "AMT_CREDIT"]),
    })
    route = json.loads(env.routing_path.read_text())
    route["roles"] = {
        "champion": {"triton_model": "credit_risk", "bundle_uri": legacy_uri},
        "challenger": {"triton_model": "credit_risk_width_2", "bundle_uri": new_uri},
    }
    env.routing_path.write_text(json.dumps(route))
    env.triton.set("7", 0.1, [0, 0, 0])
    env.triton.set("8", 0.6, [0, 0])
    env.build()

    event = env.score().json()
    assert event["model_version"] == "7" and event["probability"] == 0.1
    assert event["shadow"]["version"] == "8" and event["shadow"]["probability"] == 0.6
    assert {c["version"]: (c["model"], c["matrix"].shape) for c in env.triton.calls} == {
        "7": ("credit_risk", (1, 3)),
        "8": ("credit_risk_width_2", (1, 2)),
    }
    assert {key for key, name in env.store.reads if name == "manifest.json"} == {legacy_uri, new_uri}


def test_cloudevent_in_and_out(env):
    env.route("7")
    env.triton.set("7", 0.1, [0, 0, 0])
    env.build()
    envelope = {"specversion": "1.0", "type": "x", "source": "s", "id": "1", "data": {"sk_id_curr": "42"}}
    resp = env.client.post("/v1/score-by-id", content=json.dumps(envelope), headers={"ce-id": "evt-9"})
    assert resp.status_code == 200
    assert resp.headers["ce-specversion"] == "1.0"
    assert resp.headers["ce-type"] == "dev.knative.scoring.response"
    assert resp.headers["ce-subject"] == "42"
    assert resp.headers["ce-source"].startswith("/scoring/")
    assert resp.headers["ce-id"]
    assert resp.json()["event_id"] == "evt-9"
    assert resp.json()["band"] == "APPROVE"


def test_body_without_content_type_is_accepted(env):
    env.route("7")
    env.triton.set("7", 0.1, [0, 0, 0])
    env.build()
    resp = env.client.post("/v1/score-by-id", content=b'{"sk_id_curr": 1}')
    assert resp.status_code == 200


@pytest.mark.parametrize("body", [b"not json", b'{"nope": 1}'])
def test_invalid_requests_are_422(env, body):
    env.route("7")
    env.build()
    assert env.client.post("/v1/score-by-id", content=body).status_code == 422


def test_triton_timeout_gives_manual_review_never_approve(env):
    env.route("7")
    env.triton.set("7", error=TritonError("timeout", "Deadline Exceeded"))
    before = metric("scoring_unavailable_decisions_total", cause="timeout")
    env.build()
    event = env.score().json()
    assert event["band"] == "UNDER_REVIEW" and event["status"] == "manual_review"
    assert event["reasons"] == ["model_unavailable"]
    assert event["score"] is None and "probability" not in event
    assert event["model_version"] == "7"
    assert event["event_id"] and event["decided_at"]
    assert metric("scoring_unavailable_decisions_total", cause="timeout") == before + 1


def test_no_champion_routed_is_unavailable(env, logs):
    env.route(None)
    env.build()
    event = env.score().json()
    assert event["band"] == "UNDER_REVIEW" and event["reasons"] == ["model_unavailable"]
    assert event["model_version"] is None
    assert env.triton.calls == []
    assert any(r["event"] == "scoring.model_unavailable" and r["extra"]["cause"] == "no_champion" for r in logs)


def test_bundle_that_fails_verification_means_unavailable(env, logs):
    env.route("7")
    env.store.files[("7", "reason_map.json")] = b'{"EXT_SOURCE_1": "TAMPERED"}'
    env.build()
    event = env.score().json()
    assert event["band"] == "UNDER_REVIEW" and event["reasons"] == ["model_unavailable"]
    assert env.triton.calls == []
    assert any(r["event"] == "scoring.bundle_rejected" for r in logs)


def test_shadow_is_reported_and_never_changes_the_decision(env):
    env.route("7", "8")
    env.triton.set("7", 0.1, [0, 0, 0])
    env.triton.set("8", 0.6, [0.5, 0.2, 0.0])
    env.build()
    event = env.score().json()
    assert event["band"] == "APPROVE" and event["model_version"] == "7"
    assert event["probability"] == 0.1
    shadow = event["shadow"]
    assert shadow["version"] == "8" and shadow["probability"] == 0.6 and shadow["band"] == "REJECT"
    assert shadow["reason_codes"] == ["EXT_SCORE_LOW", "CREDIT_AMOUNT_HIGH"]
    assert shadow["latency_ms"] >= 0
    assert {c["version"] for c in env.triton.calls} == {"7", "8"}


def test_shadow_uses_its_own_timeout_and_the_same_features(env):
    env.route("7", "8")
    env.settings.shadow_timeout_ms = 120
    env.triton.set("7", 0.1, [0, 0, 0])
    env.triton.set("8", 0.1, [0, 0, 0])
    env.build()
    env.score()
    by_version = {c["version"]: c for c in env.triton.calls}
    assert by_version["8"]["timeout_s"] == pytest.approx(0.12)
    assert np.array_equal(by_version["7"]["matrix"], by_version["8"]["matrix"])
    assert len(env.features.fetches) == 1


def test_shadow_failure_is_isolated(env):
    env.route("7", "8")
    env.triton.set("7", 0.1, [0, 0, 0])
    env.triton.set("8", error=TritonError("timeout"))
    env.build()
    event = env.score().json()
    assert event["band"] == "APPROVE" and event["probability"] == 0.1
    assert event["shadow"] == {"version": "8", "error": "timeout"}


def test_shadow_bundle_not_usable_is_reported_not_fatal(env):
    env.route("7", "8")
    env.store.files[("8", "preprocess.json")] = b"{}"
    env.triton.set("7", 0.1, [0, 0, 0])
    env.build()
    event = env.score().json()
    assert event["band"] == "APPROVE"
    assert event["shadow"] == {"version": "8", "error": "bundle_unavailable"}


def test_shadow_is_still_reported_when_champion_is_unavailable(env):
    env.route("7", "8")
    env.triton.set("7", error=TritonError("triton_error"))
    env.triton.set("8", 0.1, [0, 0, 0])
    env.build()
    event = env.score().json()
    assert event["band"] == "UNDER_REVIEW" and event["reasons"] == ["model_unavailable"]
    assert event["shadow"]["band"] == "APPROVE"


def test_reason_codes_come_from_treeshap_in_order(env):
    env.route("7")
    # AMT_CREDIT pushes risk up most, then EXT_SOURCE_1; CODE_X has no reason code even though it is large.
    env.triton.set("7", 0.3, [0.2, 0.9, 1.5])
    env.build()
    event = env.score().json()
    assert event["band"] == "UNDER_REVIEW"
    assert event["reason_codes"] == ["CREDIT_AMOUNT_HIGH", "EXT_SCORE_LOW"]


def test_non_additive_treeshap_warns_and_still_decides(env, logs):
    env.route("7")
    env.triton.set("7", 0.5, shap=np.array([0.4, 0.1, 0.0, 5.0]))
    env.build()
    event = env.score().json()
    assert event["band"] == "REJECT" and event["probability"] == 0.5
    assert event["reason_codes"] == []
    assert event["explanation"]["additive_ok"] is False
    warnings = [r for r in logs if r["event"] == "scoring.explanation_not_additive"]
    assert warnings and warnings[0]["level"] == "WARNING"


def test_per_class_treeshap_uses_the_positive_class_block(env):
    env.route("7")
    positive = additive_shap(0.5, [0.4, 0.1, 0.0])
    env.triton.set("7", 0.5, shap=np.concatenate([-positive, positive]))
    env.build()
    event = env.score().json()
    assert event["explanation"]["additive_ok"] is True
    assert event["reason_codes"] == ["EXT_SCORE_LOW", "CREDIT_AMOUNT_HIGH"]


def test_wrong_size_treeshap_gives_no_explanation_but_a_decision(env):
    env.route("7")
    env.triton.set("7", 0.5, shap=np.array([1.0, 2.0]))
    env.build()
    event = env.score().json()
    assert event["band"] == "REJECT" and "explanation" not in event and event["reason_codes"] == []


def test_missing_online_feature_is_counted_and_scored(env):
    env.route("7")
    env.features.values["EXT_SOURCE_1"] = None
    env.triton.set("7", 0.1, [0, 0, 0])
    before = metric("scoring_feature_missing_total", feature="EXT_SOURCE_1")
    unrelated = metric("scoring_feature_missing_total", feature="AMT_CREDIT")
    env.build()
    assert env.score().json()["band"] == "APPROVE"
    assert metric("scoring_feature_missing_total", feature="EXT_SOURCE_1") == before + 1
    assert metric("scoring_feature_missing_total", feature="AMT_CREDIT") == unrelated


def test_no_feature_data_for_customer_is_unavailable(env):
    from scoring.features import FeatureDataUnavailable

    env.route("7")
    env.features.error = FeatureDataUnavailable("none")
    env.build()
    event = env.score().json()
    assert event["band"] == "UNDER_REVIEW" and event["reasons"] == ["feature_data_unavailable"]
    assert env.triton.calls == []


def test_direct_score_endpoint(env):
    env.route("7")
    env.triton.set("7", 0.3, [0.2, 0.9, 0.0])
    env.build()
    resp = env.client.post("/v1/score", json={"features": {"EXT_SOURCE_1": 0.2, "AMT_CREDIT": 1.0, "CODE_X": "a"}})
    body = resp.json()
    assert resp.status_code == 200
    assert body["probability"] == 0.3 and body["band"] == "UNDER_REVIEW"
    assert body["model_name"] == "credit_risk_model" and body["model_version"] == "7"
    assert body["reason_codes"] == ["CREDIT_AMOUNT_HIGH", "EXT_SCORE_LOW"]


def test_readiness_tracks_champion_bundle_without_affecting_liveness(env):
    env.route(None)
    client = env.build()
    assert client.get("/livez").status_code == 200
    assert client.get("/readyz").status_code == 503

    env.route("7")
    env.registry.refresh()
    assert client.get("/readyz").status_code == 200


def test_metrics_and_health(env):
    env.route("7", "8")
    env.triton.set("7", 0.1, [0, 0, 0])
    env.triton.set("8", 0.1, [0, 0, 0])
    env.build()
    env.score()
    health = env.client.get("/healthz").json()
    assert health["status"] == "healthy" and health["version"] == "7" and health["challenger"] == "8"
    assert health["champion_loaded"] is True
    text = env.client.get("/metrics").text
    for name in ("scoring_requests_total", "scoring_triton_latency_seconds_bucket", "scoring_feature_missing_total",
                 "scoring_unavailable_decisions_total"):
        assert name in text
    assert 'role="champion"' in text and 'role="shadow"' in text


def test_decided_event_is_logged(env, logs):
    env.route("7")
    env.triton.set("7", 0.1, [0, 0, 0])
    env.build()
    env.score()
    decided = [r for r in logs if r["event"] == "scoring.decided"]
    assert decided and decided[0]["extra"]["model_version"] == "7"


def test_create_app_rejects_injected_engine_without_registry(env):
    from scoring.app import create_app

    with pytest.raises(ValueError, match="registry"):
        create_app(env.settings, engine=object(), registry=None)


async def test_lifespan_closes_owned_triton_scorer_on_shutdown(env, monkeypatch):
    from scoring import app as app_module
    from scoring.registry import ModelRegistry
    from scoring.routing import RoutingWatcher

    closed = []

    class FakeOwnedTriton:
        def __init__(self, url, model):
            self.url, self.model = url, model

        def close(self):
            closed.append((self.url, self.model))

    monkeypatch.setattr(app_module, "TritonScorer", FakeOwnedTriton)
    env.route("7")
    registry = ModelRegistry(RoutingWatcher(env.routing_path), env.store, env.features, retry_seconds=0.0)
    app = app_module.create_app(env.settings, registry=registry, features=env.features)
    async with app.router.lifespan_context(app):
        assert registry.bundle("7") is not None
    assert closed == [(env.settings.triton_url, env.settings.triton_model)]


def test_routing_cutover_waits_for_the_new_champion_bundle(env):
    env.route("7")
    env.triton.set("7", 0.1, [0, 0, 0])
    env.triton.set("8", 0.2, [0, 0, 0])
    env.build()
    assert env.registry.routing.champion == "7"

    # The new champion's bundle is not in storage yet: version 7 keeps serving and the routing in force does not move.
    env.route("8", manifests={"8": "0" * 64})
    env.registry.refresh()
    assert env.registry.routing.champion == "7"
    assert env.registry.bundle("7") is not None and env.registry.bundle("8") is None
    assert env.score().json()["model_version"] == "7"

    # Once the bundle can be loaded, routing and bundles switch together.
    env.route("8")
    env.registry.refresh()
    routing, bundles = env.registry.snapshot()
    assert routing.champion == "8" and set(bundles) == {"8"}
    assert env.score().json()["model_version"] == "8"
