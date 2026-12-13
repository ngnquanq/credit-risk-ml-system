"""Model bundles: the files that travel with a model version, verified before use.

Layout in bucket ``model-bundles``: ``credit_risk/<version>/{preprocess.json, feature_order.json,
reason_map.json, feast_metadata.yaml, manifest.json, ...}``. The routing file carries the sha256 of
each version's ``manifest.json``; the manifest carries the sha256 of every other file. A bundle is
usable only when the manifest and scoring artifacts match, so a tampered or half-written bundle is never scored with.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from typing import Any, Mapping, Optional, Protocol

import yaml

from preprocessing import params_digest

from scoring.explain import ReasonMap

from serving_bundle import (
    FEATURE_BINS, MANIFEST, SCORE_BINS, SCORING_FILES, BundleError, parse_manifest, verified_read,
)


class BundleRejected(Exception):
    """The bundle cannot be used. ``reason`` is a short machine-readable cause."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


class BundleStore(Protocol):
    def read(self, version: str, name: str) -> bytes: ...
    def read_at(self, uri: str, name: str) -> bytes: ...


class S3BundleStore:
    """Reads ``<prefix>/<version>/<name>`` from an S3-compatible bucket with read-only credentials."""

    def __init__(self, *, endpoint_url: str, bucket: str, prefix: str, access_key_id: Optional[str],
                 secret_access_key: Optional[str], region: str):
        from awsconfig import s3_client  # imported here: only the running service needs boto3

        self._bucket = bucket
        self._prefix = prefix.strip("/")
        self._client = s3_client(
            endpoint_url=endpoint_url,
            region=region,
            access_key_id=access_key_id,
            secret_access_key=secret_access_key,
            connect_timeout=3,
            read_timeout=10,
            max_attempts=2,
        )

    def read(self, version: str, name: str) -> bytes:
        key = f"{self._prefix}/{version}/{name}"
        return self._client.get_object(Bucket=self._bucket, Key=key)["Body"].read()

    def read_at(self, uri: str, name: str) -> bytes:
        bucket, _, prefix = uri.removeprefix("s3://").partition("/")
        return self._client.get_object(Bucket=bucket, Key=f"{prefix.rstrip('/')}/{name}")["Body"].read()


@dataclass(frozen=True)
class Bundle:
    version: str
    manifest_sha256: str
    params: Mapping[str, Any]
    feature_order: tuple[str, ...]
    reason_map: ReasonMap
    feast_metadata: Mapping[str, Any]
    manifest: Mapping[str, Any]
    # Feast reference (view:feature) -> model column, resolved against the live registry after the hashes pass.
    feast_columns: Mapping[str, str] = field(default_factory=dict)
    # Optional CSI baseline (feature_bins.json). Older bundles have none; their decisions carry no bin codes.
    feature_bins: Optional[Mapping[str, Any]] = None
    bundle_uri: str | None = None

    @property
    def feature_set_sha256(self) -> Optional[str]:
        return self.feast_metadata.get("feature_set_sha256") or self.manifest.get("feature_set_sha256")


def load_bundle(
    store: BundleStore, version: str, expected_manifest_sha256: Optional[str], *, bundle_uri: str | None = None,
) -> Bundle:
    """Download and verify one bundle. Raises :class:`BundleRejected` when it cannot be trusted.

    Storage errors (network, missing object) propagate as they are: they are transient or a
    missing bundle, not evidence of tampering, and the caller retries them.
    """
    if not expected_manifest_sha256:
        raise BundleRejected("manifest_not_in_routing", f"routing has no manifest hash for version {version}")
    def read(name: str) -> bytes:
        if bundle_uri is not None:
            return store.read_at(bundle_uri, name)
        return store.read(version, name)

    try:
        manifest = parse_manifest(read(MANIFEST), expected_sha=expected_manifest_sha256)
        blobs = {name: verified_read(manifest, name, read) for name in SCORING_FILES}
        for name in (SCORE_BINS, FEATURE_BINS):
            if name in manifest["files"]:
                blobs[name] = verified_read(manifest, name, read)
    except BundleError as exc:
        raise BundleRejected(exc.reason, str(exc)) from exc

    try:
        params = json.loads(blobs["preprocess.json"])
        order = json.loads(blobs["feature_order.json"])
        reasons = json.loads(blobs["reason_map.json"])
        metadata = yaml.safe_load(blobs["feast_metadata.yaml"])
    except (ValueError, yaml.YAMLError) as exc:
        raise BundleRejected("file_unparseable", str(exc)) from exc

    if not all(isinstance(item, dict) for item in (params, reasons, metadata)):
        raise BundleRejected("file_unparseable", "preprocessing, reason map and Feast metadata must be mappings")
    if not isinstance(order, list) or order != params.get("feature_order"):
        raise BundleRejected("feature_order_mismatch", "feature_order.json differs from preprocess.json")
    expected_digest = manifest.get("preprocess_params_sha256")
    if expected_digest and params_digest(params) != expected_digest:
        raise BundleRejected("params_digest_mismatch", "preprocess.json")
    n_features = manifest.get("n_features")
    if n_features is not None and int(n_features) != len(order):
        raise BundleRejected("n_features_mismatch", f"manifest {n_features}, feature_order {len(order)}")

    try:
        feature_bins = json.loads(blobs[FEATURE_BINS]) if FEATURE_BINS in blobs else None
    except ValueError as exc:
        raise BundleRejected("file_unparseable", str(exc)) from exc

    return Bundle(
        version=version,
        manifest_sha256=expected_manifest_sha256,
        params=params,
        feature_order=tuple(order),
        reason_map=ReasonMap(dict(reasons)),
        feast_metadata=metadata,
        manifest=manifest,
        feature_bins=feature_bins,
        bundle_uri=bundle_uri,
    )
