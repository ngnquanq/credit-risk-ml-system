"""The serving bundle written by training (services/model-lifecycle/training/serving_export.py): files, manifest, checks."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from preprocessing import params_digest

MODEL_FILE = "xgboost.ubj"
MANIFEST = "manifest.json"
GOLDEN = "golden.parquet"
PARAMS = "preprocess.json"
ORDER = "feature_order.json"
# What the promoter itself reads. Every other file the manifest lists (reason map, score bins, validation report, ...)
# is copied to the bundles bucket as it is; the model goes to the Triton repository.
REQUIRED_FILES = (MODEL_FILE, PARAMS, ORDER, GOLDEN)


def bundle_files(manifest: dict) -> list[str]:
    """Files that go to the bundles bucket: everything the manifest lists except the model."""
    return sorted(name for name in manifest["files"] if name != MODEL_FILE)


class BundleError(RuntimeError):
    """The bundle is incomplete or does not match its manifest."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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
    return json.loads(path.read_text(encoding="utf-8"))


def verify_bundle(directory: Path) -> dict:
    """Check every file against the manifest and the manifest against itself. Returns the manifest."""
    manifest = read_manifest(directory)
    files = manifest.get("files") or {}
    for required in REQUIRED_FILES:
        if required not in files:
            raise BundleError(f"{required} is not listed in the manifest")
    for name, expected in files.items():
        path = directory / name
        if not path.is_file():
            raise BundleError(f"{name} is listed in the manifest but missing")
        if sha256_file(path) != expected:
            raise BundleError(f"sha256 mismatch for {name}")
    params = json.loads((directory / PARAMS).read_text(encoding="utf-8"))
    if params_digest(params) != manifest.get("preprocess_params_sha256"):
        raise BundleError("preprocess.json does not match preprocess_params_sha256")
    order = json.loads((directory / ORDER).read_text(encoding="utf-8"))
    if order != params.get("feature_order") or len(order) != manifest.get("n_features"):
        raise BundleError("feature_order.json, preprocess.json and n_features disagree")
    return manifest


def manifest_sha(directory: Path) -> str:
    return sha256_file(directory / MANIFEST)
