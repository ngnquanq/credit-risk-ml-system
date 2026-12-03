"""Routing reload and bundle verification."""

import json

import pytest

from scoring.bundles import BundleRejected, load_bundle
from scoring.routing import RoutingWatcher, parse_routing

from scoring_support import sha


def test_parse_routing():
    r = parse_routing(json.dumps({"model": "credit_risk", "champion": 7, "challenger": None, "previous": "6",
                                  "updated_at": "t", "manifests": {"7": "abc"}}))
    assert (r.champion, r.challenger, r.previous) == ("7", None, "6")
    assert r.versions == ["7"] and r.manifests == {"7": "abc"}


def test_initial_routing_has_no_champion(tmp_path):
    watcher = RoutingWatcher(tmp_path / "missing.json")
    routing, changed, error = watcher.poll()
    assert routing.champion is None and not changed and error is None


def test_watcher_reports_changes_once(tmp_path):
    path = tmp_path / "routing.json"
    watcher = RoutingWatcher(path)
    path.write_text(json.dumps({"champion": "7", "manifests": {}}))
    assert watcher.poll()[1] is True
    assert watcher.poll()[1] is False
    path.write_text(json.dumps({"champion": "8", "manifests": {}}))
    routing, changed, _ = watcher.poll()
    assert changed and routing.champion == "8"


def test_invalid_routing_keeps_the_previous_one(tmp_path):
    path = tmp_path / "routing.json"
    watcher = RoutingWatcher(path)
    path.write_text(json.dumps({"champion": "7"}))
    watcher.poll()
    path.write_text("{not json")
    routing, changed, error = watcher.poll()
    assert routing.champion == "7" and not changed and error.startswith("invalid")
    assert watcher.poll()[2] is None  # reported once


def test_registry_follows_routing_changes_and_logs_them(env, logs):
    env.route("7")
    env.triton.set("7", 0.1, [0, 0, 0])
    env.triton.set("8", 0.1, [0, 0, 0])
    env.build()
    assert env.score().json()["model_version"] == "7"
    env.route("8")
    env.registry.refresh()
    assert env.score().json()["model_version"] == "8"
    assert env.registry.bundle("7") is None  # no longer routed, dropped
    changes = [r for r in logs if r["event"] == "scoring.routing_changed"]
    assert [c["extra"]["champion"] for c in changes] == ["7", "8"]
    assert changes[1]["extra"]["previous_champion"] == "7"


def test_rollback_to_a_loaded_version_does_not_refetch_it(env):
    env.route("7", "8")
    env.build()
    reads = len(env.store.reads)
    env.route("7", None)
    env.registry.refresh()
    assert len(env.store.reads) == reads


def test_valid_bundle_loads(env):
    manifest_sha = env.store.put_bundle("7")
    bundle = load_bundle(env.store, "7", manifest_sha)
    assert bundle.version == "7" and bundle.feature_order == ("EXT_SOURCE_1", "AMT_CREDIT", "CODE_X")
    assert bundle.feature_set_sha256 == "fs-sha"
    assert bundle.reason_map.codes["AMT_CREDIT"] == "CREDIT_AMOUNT_HIGH"


@pytest.mark.parametrize("name", ["preprocess.json", "feature_order.json", "reason_map.json", "feast_metadata.yaml"])
def test_tampered_file_is_rejected(env, name):
    manifest_sha = env.store.put_bundle("7")
    env.store.files[("7", name)] += b" "
    with pytest.raises(BundleRejected) as err:
        load_bundle(env.store, "7", manifest_sha)
    assert err.value.reason == "file_hash_mismatch" and err.value.detail == name


def test_manifest_not_matching_routing_is_rejected(env):
    env.store.put_bundle("7")
    with pytest.raises(BundleRejected) as err:
        load_bundle(env.store, "7", sha(b"something else"))
    assert err.value.reason == "manifest_hash_mismatch"


def test_manifest_edited_with_matching_file_hashes_is_still_rejected(env):
    """An attacker who rewrites a file and the manifest still cannot match the hash the promoter routed."""
    routed = env.store.put_bundle("7")
    manifest = json.loads(env.store.files[("7", "manifest.json")])
    env.store.files[("7", "reason_map.json")] = b'{"AMT_CREDIT": "X"}'
    manifest["files"]["reason_map.json"] = sha(env.store.files[("7", "reason_map.json")])
    env.store.files[("7", "manifest.json")] = json.dumps(manifest).encode()
    with pytest.raises(BundleRejected):
        load_bundle(env.store, "7", routed)


def test_routing_without_a_manifest_hash_is_rejected(env):
    env.store.put_bundle("7")
    with pytest.raises(BundleRejected) as err:
        load_bundle(env.store, "7", None)
    assert err.value.reason == "manifest_not_in_routing"


def test_file_missing_from_manifest_is_rejected(env):
    env.store.put_bundle("7")
    manifest = json.loads(env.store.files[("7", "manifest.json")])
    del manifest["files"]["reason_map.json"]
    raw = json.dumps(manifest).encode()
    env.store.files[("7", "manifest.json")] = raw
    with pytest.raises(BundleRejected) as err:
        load_bundle(env.store, "7", sha(raw))
    assert err.value.reason == "file_not_in_manifest"


def test_rejected_bundle_is_not_retried_until_routing_changes(env):
    env.route("7")
    env.store.files[("7", "preprocess.json")] = b"{}"
    env.build()
    reads = len(env.store.reads)
    env.registry.refresh()
    env.registry.refresh()
    assert len(env.store.reads) == reads
    assert env.registry.bundle("7") is None


def test_bundle_the_registry_does_not_list_yet_is_retried(env):
    """A cold or lagging Feast registry must not leave a pod without that version until its next restart."""
    from scoring.bundles import BundleRejected

    env.route("7")
    original = env.features.resolve
    env.features.resolve = lambda bundle: (_ for _ in ()).throw(BundleRejected("features_not_in_registry", "EXT_SOURCE_1"))
    env.build()
    assert env.registry.bundle("7") is None
    env.features.resolve = original
    env.registry.refresh()  # retry_seconds is 0 in tests
    assert env.registry.bundle("7") is not None


def test_storage_outage_is_retried(env):
    env.route("7")
    saved = dict(env.store.files)
    env.store.files.clear()
    env.build()
    assert env.registry.bundle("7") is None
    env.store.files.update(saved)
    env.registry.refresh()  # retry_seconds is 0 in tests
    assert env.registry.bundle("7") is not None
