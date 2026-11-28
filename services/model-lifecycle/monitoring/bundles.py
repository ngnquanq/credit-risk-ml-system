"""Reads the baseline files of a model version: ``score_bins.json`` and ``feature_bins.json`` from the ``model-bundles`` bucket."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Optional, Protocol

MODEL_PREFIX = "credit_risk"


class BundleStore(Protocol):
    def get_json(self, version: str, name: str) -> Mapping[str, Any]: ...


class S3BundleStore:
    """``s3://<bucket>/credit_risk/<version>/<name>`` on the serving MinIO. Credentials are read-only (``model-bundles-reader``)."""

    def __init__(self, endpoint_url: str, bucket: str = "model-bundles", prefix: str = MODEL_PREFIX, client: Optional[Any] = None):
        if client is None:
            from awsconfig import s3_client  # imported lazily: only the real job needs boto3

            client = s3_client(endpoint_url=endpoint_url)
        self._client, self._bucket, self._prefix = client, bucket, prefix

    def get_json(self, version: str, name: str) -> Mapping[str, Any]:
        body = self._client.get_object(Bucket=self._bucket, Key=f"{self._prefix}/{version}/{name}")["Body"].read()
        return json.loads(body)


class DirBundleStore:
    """``<root>/<version>/<name>``: a local copy of the bucket, or an unpacked MLflow ``serving/`` folder per version."""

    def __init__(self, root: str):
        self._root = Path(root)

    def get_json(self, version: str, name: str) -> Mapping[str, Any]:
        return json.loads((self._root / version / name).read_text(encoding="utf-8"))
