from __future__ import annotations

import csv
import hashlib
import io
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "services" / "warehouse-orchestration"))
from retraining_logic import (  # noqa: E402
    MissingPolicyEvidence,
    build_policy_review_package,
    confirmed_drift_reports,
    evidence_revision,
    retraining_evidence_revision,
    FEATURE_SETS,
    FEATURE_SET_SHA256,
    validate_drift_signal,
    validate_feature_contract,
    validate_retraining_config,
    candidate_run_name,
    verify_retraining_snapshot_payload,
    validate_snapshot_manifest,
    verify_published_manifest,
    verify_labeled_csv,
)


@pytest.mark.parametrize(
    ("curve", "recommendations", "missing_table"),
    [([], [{"anchor": "current_policy"}], "policy_strategy_curve"),
     ([{"cutoff": 0.25}], [], "policy_recommendation")],
)
def test_policy_review_reports_missing_evidence(curve, recommendations, missing_table):
    now = datetime(2026, 11, 30, tzinfo=timezone.utc)
    windows = [(datetime(2026, 11, 28, tzinfo=timezone.utc), 0.3), (now, 0.4)]

    with pytest.raises(MissingPolicyEvidence, match=f"no {missing_table} rows for model version 7"):
        build_policy_review_package("7", windows, curve, recommendations, now=now)


def _csv(ids=(101, 102, 103), labels=(0, 1, 0)) -> bytes:
    stream = io.StringIO()
    writer = csv.writer(stream)
    features = FEATURE_SETS["legacy-v1"]
    writer.writerow(["SK_ID_CURR", "TARGET", *features])
    values = [1000] * len(features)
    writer.writerows([[key, label, *values] for key, label in zip(ids, labels)])
    return stream.getvalue().encode()


def _manifest(body: bytes) -> dict:
    return {
        "schema_version": 1,
        "snapshot_id": "snapshot-2026-11-30",
        "created_at_utc": "2026-11-30T10:00:00Z",
        "tables": {"application_train": {
            "key": "snapshots/snapshot-2026-11-30/application_train.csv",
            "sha256": hashlib.sha256(body).hexdigest(),
            "bytes": len(body),
            "row_count": 100,
            "format": "csv",
        }},
    }


def test_alert_requires_expected_firing_model_alert():
    payload = {"status": "firing", "alerts": [{"status": "firing", "labels": {
        "alertname": "CreditRiskScoreDrift", "model_version": "7",
    }}]}
    assert validate_drift_signal(payload) == "7"
    with pytest.raises(ValueError):
        validate_drift_signal({**payload, "status": "resolved"})


def test_two_fresh_reports_require_same_champion_minimum_rows_and_spacing():
    now = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
    reports = [
        {"model_version": "v1", "window": {"from": "2026-11-28T00:00:00Z", "to": "2026-11-29T00:00:00Z"},
         "score_psi": {"psi": 0.26, "n": 100}},
        {"model_version": "v1", "window": {"from": "2026-11-29T00:00:00Z", "to": "2026-11-30T00:00:00Z"},
         "score_psi": {"psi": 0.25, "n": 100}},
        {"model_version": "v2", "window": {"from": "2026-11-29T01:00:00Z", "to": "2026-11-30T01:00:00Z"},
         "score_psi": {"psi": 0.9, "n": 200}},
    ]
    for report in reports:
        report["input_quality"] = {"status": "stable", "rows": report["score_psi"]["n"]}
        report["csi"] = {"ranked": [{"missing_rate": 0.10, "expected_missing_rate": 0.10}]}
    assert len(confirmed_drift_reports(reports, model_version="v1", now=now)) == 2
    for quality in (None, {"status": "investigate", "rows": 100}, {"status": "stable", "rows": 99}):
        with pytest.raises(ValueError, match="healthy input"):
            confirmed_drift_reports([reports[0], {**reports[1], "input_quality": quality}],
                                    model_version="v1", now=now)
    broken = {**reports[1], "csi": {"ranked": [{"missing_rate": 0.50, "expected_missing_rate": 0.10}]}}
    with pytest.raises(ValueError, match="healthy input"):
        confirmed_drift_reports([reports[0], broken], model_version="v1", now=now)
    with pytest.raises(ValueError):
        confirmed_drift_reports(reports[1:], model_version="v1", now=now)
    overlapping = [reports[0], {**reports[1], "window": {
        "from": "2026-11-28T12:00:00Z", "to": "2026-11-29T12:00:00Z",
    }}]
    with pytest.raises(ValueError, match="non-overlapping"):
        confirmed_drift_reports(overlapping, model_version="v1", now=now)


def test_evidence_revision_is_order_independent_and_content_sensitive():
    reports = [
        {"model_version": "v1", "window": {"from": "a", "to": "b"}, "score_psi": {"psi": 0.25}},
        {"model_version": "v1", "window": {"from": "c", "to": "d"}, "score_psi": {"psi": 0.26}},
        {"model_version": "v2", "window": {"from": "x", "to": "y"}},
    ]
    revision = evidence_revision(reports, model_version="v1")
    assert len(revision) == 64
    assert evidence_revision(list(reversed(reports)), model_version="v1") == revision
    changed = [{**reports[0], "score_psi": {"psi": 0.27}}, reports[1], reports[2]]
    assert evidence_revision(changed, model_version="v1") != revision
    with pytest.raises(ValueError, match="missing"):
        evidence_revision(reports, model_version="v3")


def test_retraining_revision_tracks_window_boundaries_and_snapshot_checksum():
    windows = [{"start": "a", "end": "b", "psi": 0.26}, {"start": "b", "end": "c", "psi": 0.27}]
    revision = retraining_evidence_revision("v1", windows, "a" * 64)
    assert retraining_evidence_revision("v1", windows, "b" * 64) != revision
    assert retraining_evidence_revision("v2", windows, "a" * 64) != revision
    assert retraining_evidence_revision("v1", [windows[0], {**windows[1], "end": "d"}], "a" * 64) != revision


def test_manifest_and_labeled_snapshot_verify_integrity_and_classes():
    body = _csv(tuple(range(100)), tuple([0, 1] * 50))
    manifest = _manifest(body)
    assert validate_snapshot_manifest(manifest, expected_id="snapshot-2026-11-30")["row_count"] == 100
    assert verify_labeled_csv(body, manifest["tables"]["application_train"])["positive_rows"] == 50
    with pytest.raises(ValueError, match="SHA256"):
        verify_labeled_csv(body + b"\n", manifest["tables"]["application_train"])


def test_published_pointer_must_hash_exact_manifest_at_expected_path():
    body = _csv(tuple(range(100)), tuple([0, 1] * 50))
    manifest = _manifest(body)
    encoded = __import__("json").dumps(manifest, sort_keys=True).encode()
    pointer = {
        "schema_version": 1,
        "snapshot_id": manifest["snapshot_id"],
        "manifest_key": "snapshots/snapshot-2026-11-30/manifest.json",
        "manifest_sha256": hashlib.sha256(encoded).hexdigest(),
        "published_at_utc": "2026-11-30T11:00:00Z",
    }
    checked, _ = verify_published_manifest(
        pointer, encoded, prefix="snapshots", now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
    )
    assert checked["snapshot_id"] == manifest["snapshot_id"]
    with pytest.raises(ValueError, match="SHA256"):
        verify_published_manifest(
            pointer, encoded + b" ", prefix="snapshots", now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
        )
    with pytest.raises(ValueError, match="stale"):
        verify_published_manifest(
            pointer, encoded, prefix="snapshots", now=datetime(2027, 1, 1, tzinfo=timezone.utc)
        )


def test_labeled_snapshot_fails_closed_on_duplicate_keys_and_single_class():
    entry = {"bytes": 1000, "row_count": 100, "sha256": "0" * 64}
    # Provide matching metadata so the failing condition is the label/key contract.
    body = _csv(tuple([101] * 100), tuple([0, 1] * 50))
    entry.update(bytes=len(body), sha256=hashlib.sha256(body).hexdigest())
    with pytest.raises(ValueError, match="duplicate"):
        verify_labeled_csv(body, entry)

    body = _csv(tuple(range(100)), tuple([0] * 100))
    entry.update(bytes=len(body), sha256=hashlib.sha256(body).hexdigest())
    with pytest.raises(ValueError, match="both classes"):
        verify_labeled_csv(body, entry)


def test_labeled_snapshot_fails_closed_on_invalid_numeric_feature_values():
    body = _csv(tuple(range(100)), tuple([0, 1] * 50)).decode()
    body = body.replace(",1000", ",not-a-number", 1).encode()
    entry = {"bytes": len(body), "row_count": 100, "sha256": hashlib.sha256(body).hexdigest()}
    with pytest.raises(ValueError, match="non-numeric"):
        verify_labeled_csv(body, entry)


def test_model_version_feature_contract_is_exact_and_config_is_pinned():
    feature_manifest = __import__("json").loads(
        (Path(__file__).resolve().parents[3] / "contracts" / "feature_catalog" / "sets" / "legacy-v1.json").read_text()
    )
    digest = hashlib.sha256(__import__("json").dumps({
        "version": feature_manifest["version"], "features": feature_manifest["features"]
    }, sort_keys=True).encode()).hexdigest()
    contract = {
        "feature_set_version": "legacy-v1",
        "feature_set_sha256": digest,
        "model_signature": {"inputs": list(FEATURE_SETS["legacy-v1"])},
    }
    validated = validate_feature_contract(contract, feature_manifest)
    assert validated["features"] == list(FEATURE_SETS["legacy-v1"])
    assert validate_retraining_config({"base_params": {"random_state": 17}}, validated) == {
        "base_params": {"random_state": 17},
        "feature_set_version": "legacy-v1",
        "feature_set_sha256": digest,
    }
    with pytest.raises(ValueError, match="incompatible"):
        validate_feature_contract({**contract, "model_signature": {"inputs": list(reversed(contract["model_signature"]["inputs"]))}}, feature_manifest)
    with pytest.raises(ValueError, match="feature_set_version"):
        validate_retraining_config({"feature_set_version": "v2-no-gender"}, validated)
    with pytest.raises(ValueError, match="feature_set_sha256"):
        validate_retraining_config({"feature_set_sha256": "b" * 64}, validated)
    with pytest.raises(ValueError, match="digest or order"):
        validate_feature_contract({**contract, "feature_set_sha256": "b" * 64}, feature_manifest)


def test_catalog_sets_match_retraining_feature_order_and_digests():
    sets_dir = Path(__file__).resolve().parents[3] / "contracts" / "feature_catalog" / "sets"
    set_files = {path.stem: path for path in sets_dir.glob("*.json")}
    assert set_files.keys() == FEATURE_SETS.keys() == FEATURE_SET_SHA256.keys()

    for version, path in set_files.items():
        manifest = json.loads(path.read_text())
        assert manifest["version"] == version
        names = tuple(feature["name"] for feature in manifest["features"])
        digest = hashlib.sha256(json.dumps({
            "version": version, "features": manifest["features"],
        }, sort_keys=True).encode()).hexdigest()

        assert names == FEATURE_SETS[version], version
        assert digest == FEATURE_SET_SHA256[version], version


def test_model_version_contract_fails_closed_when_metadata_is_missing_or_invalid():
    with pytest.raises(ValueError, match="unsupported"):
        validate_feature_contract({"feature_set_version": "unknown"})
    with pytest.raises(ValueError, match="sha256"):
        validate_feature_contract({
            "feature_set_version": "legacy-v1",
            "feature_set_sha256": "invalid",
            "model_signature": {"inputs": list(FEATURE_SETS["legacy-v1"])},
        }, {"version": "legacy-v1", "features": []})


def test_candidate_run_name_keeps_hash_of_complete_inputs_with_long_identifiers():
    inputs = {"model_version": "7" * 180, "snapshot_id": "snapshot-" + "x" * 180,
              "config": {"random_state": 42}}
    first = candidate_run_name(inputs)
    assert len(first) <= 120
    assert first.endswith(hashlib.sha256(__import__("json").dumps(
        inputs, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()[:24])
    assert candidate_run_name(inputs) == first
    assert candidate_run_name({**inputs, "config": {"random_state": 43}}) != first


def test_retraining_payload_checksum_is_required_and_verified():
    payload = b"pinned application_train bytes"
    source = {"snapshot_sha256": hashlib.sha256(payload).hexdigest()}
    assert verify_retraining_snapshot_payload(payload, source) == source["snapshot_sha256"]
    with pytest.raises(ValueError, match="SHA256"):
        verify_retraining_snapshot_payload(payload + b"tampered", source)
    with pytest.raises(ValueError, match="snapshot_sha256"):
        verify_retraining_snapshot_payload(payload, {})
