"""The serving bundle written by training (services/model-lifecycle/training/serving_export.py): files, manifest, checks."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import yaml

from preprocessing import params_digest

from serving_bundle import (
    GOLDEN, MANIFEST, MODEL_FILE, ORDER, PARAMS, REQUIRED_FILES, BundleError,  # noqa: F401  (GOLDEN is re-exported)
    parse_manifest, require_file, sha256_bytes, verify_digest,  # noqa: F401  (sha256_bytes is re-exported)
)


def bundle_files(manifest: dict) -> list[str]:
    """Files that go to the bundles bucket: everything the manifest lists except the model."""
    return sorted(name for name in manifest["files"] if name != MODEL_FILE)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_manifest(directory: Path) -> dict:
    path = directory / MANIFEST
    if not path.is_file():
        raise BundleError(f"{MANIFEST} is missing")
    return parse_manifest(path.read_bytes())


def verify_bundle(directory: Path) -> dict:
    """Check every file against the manifest and the manifest against itself. Returns the manifest."""
    manifest = read_manifest(directory)
    for required in REQUIRED_FILES:
        require_file(manifest, required)
    for name in manifest["files"]:
        path = directory / name
        if not path.is_file():
            raise BundleError(f"{name} is listed in the manifest but missing")
        try:
            verify_digest(manifest, name, sha256_file(path))
        except BundleError as exc:
            raise BundleError(f"sha256 mismatch for {name}", reason=exc.reason) from exc
    try:
        params = json.loads((directory / PARAMS).read_bytes())
        order = json.loads((directory / ORDER).read_bytes())
        reasons = json.loads((directory / "reason_map.json").read_bytes())
        metadata = yaml.safe_load((directory / "feast_metadata.yaml").read_bytes())
    except (ValueError, yaml.YAMLError) as exc:
        raise BundleError("invalid serving metadata") from exc
    if not all(isinstance(item, dict) for item in (params, reasons, metadata)):
        raise BundleError("preprocessing, reason map and Feast metadata must be mappings")
    if params_digest(params) != manifest.get("preprocess_params_sha256"):
        raise BundleError("preprocess.json does not match preprocess_params_sha256")
    if not isinstance(order, list) or not order or order != params.get("feature_order") or len(order) != manifest.get("n_features"):
        raise BundleError("feature_order.json, preprocess.json and n_features disagree")
    return manifest


def manifest_sha(directory: Path) -> str:
    return sha256_file(directory / MANIFEST)
