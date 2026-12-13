"""Reads the baseline files of a model version: ``score_bins.json`` and ``feature_bins.json`` from the ``model-bundles`` bucket."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Optional, Protocol

from serving_bundle import (
    FEATURE_BINS, MANIFEST, SCORE_BINS, BundleError, parse_manifest, verified_read,
)

MODEL_PREFIX = "credit_risk"


class BundleStore(Protocol):
    def read(self, version: str, name: str) -> bytes: ...
    def read_at(self, uri: str, name: str) -> bytes: ...


class S3BundleStore:
    """``s3://<bucket>/credit_risk/<version>/<name>`` on the serving MinIO. Credentials are read-only (``model-bundles-reader``)."""

    def __init__(self, endpoint_url: str, bucket: str = "model-bundles", prefix: str = MODEL_PREFIX, client: Optional[Any] = None):
        if client is None:
            from awsconfig import s3_client  # imported lazily: only the real job needs boto3

            client = s3_client(endpoint_url=endpoint_url)
        self._client, self._bucket, self._prefix = client, bucket, prefix

    def read(self, version: str, name: str) -> bytes:
        return self._client.get_object(Bucket=self._bucket, Key=f"{self._prefix}/{version}/{name}")["Body"].read()

    def read_at(self, uri: str, name: str) -> bytes:
        bucket, _, prefix = uri.removeprefix("s3://").partition("/")
        if not uri.startswith("s3://") or not bucket or not prefix.strip("/"):
            raise BundleError(f"invalid bundle URI: {uri}")
        return self._client.get_object(Bucket=bucket, Key=f"{prefix.rstrip('/')}/{name}")["Body"].read()


class DirBundleStore:
    """``<root>/<version>/<name>``: a local copy of the bucket, or an unpacked MLflow ``serving/`` folder per version."""

    def __init__(self, root: str):
        self._root = Path(root)

    def read(self, version: str, name: str) -> bytes:
        return (self._root / version / name).read_bytes()


def load_bins(
    store: BundleStore, version: str, expected_sha: str | None, *, bundle_uri: str | None = None,
) -> tuple[Mapping[str, Any], Mapping[str, Any] | None]:
    if not expected_sha:
        raise BundleError(f"routing has no manifest hash for version {version}", reason="manifest_not_in_routing")

    def read(name: str) -> bytes:
        if bundle_uri is not None:
            return store.read_at(bundle_uri, name)
        return store.read(version, name)

    manifest = parse_manifest(read(MANIFEST), expected_sha=expected_sha)
    score = json.loads(verified_read(manifest, SCORE_BINS, read))
    features = None
    if FEATURE_BINS in manifest["files"]:
        features = json.loads(verified_read(manifest, FEATURE_BINS, read))
    return score, features
