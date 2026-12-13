"""Versioned serving manifest and content verification shared by bundle consumers."""

import hashlib
import json
import re

MANIFEST = "manifest.json"
MODEL_FILE = "xgboost.ubj"
PARAMS = "preprocess.json"
ORDER = "feature_order.json"
GOLDEN = "golden.parquet"
SCORE_BINS = "score_bins.json"
FEATURE_BINS = "feature_bins.json"
SCORING_FILES = (PARAMS, ORDER, "reason_map.json", "feast_metadata.yaml")
REQUIRED_FILES = (*SCORING_FILES, MODEL_FILE, GOLDEN, SCORE_BINS)
BUNDLE_SCHEMA_VERSION = 1


class BundleError(RuntimeError):
    """Artifact integrity or manifest contract failure."""

    def __init__(self, detail: str, *, reason: str = "manifest_invalid"):
        super().__init__(detail)
        self.reason = reason


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_manifest(data: bytes, *, expected_sha: str | None = None) -> dict:
    if expected_sha is not None and sha256_bytes(data) != expected_sha:
        raise BundleError("routed manifest digest differs", reason="manifest_hash_mismatch")
    try:
        manifest = json.loads(data)
    except ValueError as exc:
        raise BundleError("invalid manifest JSON") from exc
    if not isinstance(manifest, dict):
        raise BundleError("manifest must be an object")
    version = manifest.get("bundle_schema_version", 0)  # Unversioned manifests predate schema v1.
    if type(version) is not int or version not in (0, BUNDLE_SCHEMA_VERSION):
        raise BundleError(f"unsupported bundle schema version {version!r}")
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise BundleError("manifest files must be an object")
    for name, digest in files.items():
        if (
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name)
            or name == MANIFEST
            or not isinstance(digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
        ):
            raise BundleError(f"invalid file entry for {name!r}")
    required = REQUIRED_FILES if version == BUNDLE_SCHEMA_VERSION else SCORING_FILES
    for name in required:
        require_file(manifest, name)
    if version == BUNDLE_SCHEMA_VERSION:
        width = manifest.get("n_features")
        digest = manifest.get("preprocess_params_sha256")
        if type(width) is not int or width < 1:
            raise BundleError("n_features must be a positive integer")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise BundleError("preprocess_params_sha256 must be a SHA-256 digest")
    return manifest


def require_file(manifest: dict, name: str) -> str:
    try:
        return manifest["files"][name]
    except KeyError as exc:
        raise BundleError(name, reason="file_not_in_manifest") from exc


def verify_digest(manifest: dict, name: str, actual: str) -> None:
    if actual != require_file(manifest, name):
        raise BundleError(name, reason="file_hash_mismatch")


def verified_read(manifest: dict, name: str, read) -> bytes:
    require_file(manifest, name)
    data = read(name)
    verify_digest(manifest, name, sha256_bytes(data))
    return data
