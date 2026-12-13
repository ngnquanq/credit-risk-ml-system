"""The two buckets on the serving MinIO. Version folders are write-once.

    triton-models   <model>/config.pbtxt, <model>/<version>/xgboost.ubj          (Triton repository)
    model-bundles   <model>/<version>/{preprocess.json, ..., golden.parquet, manifest.json}

The bundle manifest is written last, so its presence means the version is complete.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from serving_bundle import parse_manifest

from promoter.bundle import MANIFEST, MODEL_FILE, BundleError, bundle_files, sha256_bytes, sha256_file, verify_bundle


class ConflictError(RuntimeError):
    """A version folder already holds different content. Versions are never overwritten."""


class Storage(Protocol):
    def manifest_sha(self, version: str) -> str | None: ...
    def model_present(self, version: str) -> bool: ...
    def publish(self, version: str, directory: Path) -> str: ...
    def fetch_bundle(self, version: str, dest: Path) -> Path: ...
    def freeze_training_data(self, version: str, path: Path, expected_digest: str) -> str: ...
    def get_config(self) -> str | None: ...
    def put_config(self, text: str) -> None: ...


class S3Storage:
    def __init__(self, model: str, models_bucket: str, bundles_bucket: str, endpoint_url: str | None = None, client=None):
        if client is None:
            from awsconfig import s3_client

            client = s3_client(endpoint_url=endpoint_url)
        self._s3 = client
        self._model = model
        self._models = models_bucket
        self._bundles = bundles_bucket

    def _model_key(self, version: str) -> str:
        return f"{self._model}/{version}/{MODEL_FILE}"

    def _bundle_key(self, version: str, name: str) -> str:
        return f"{self._model}/{version}/{name}"

    def _get(self, bucket: str, key: str) -> bytes | None:
        try:
            return self._s3.get_object(Bucket=bucket, Key=key)["Body"].read()
        except Exception as exc:
            if _is_missing(exc):
                return None
            raise

    def _put_once(self, bucket: str, key: str, path: Path) -> None:
        existing = self._get(bucket, key)
        if existing is not None:
            if sha256_bytes(existing) != sha256_file(path):
                raise ConflictError(f"s3://{bucket}/{key} already exists with different content")
            return
        self._s3.upload_file(str(path), bucket, key)

    def manifest_sha(self, version: str) -> str | None:
        data = self._get(self._bundles, self._bundle_key(version, MANIFEST))
        return None if data is None else sha256_bytes(data)

    def model_present(self, version: str) -> bool:
        return self._get(self._models, self._model_key(version)) is not None

    def publish(self, version: str, directory: Path) -> str:
        """Upload a verified bundle. Safe to repeat after a crash: identical files are skipped, different ones refused."""
        manifest = verify_bundle(directory)
        self._put_once(self._models, self._model_key(version), directory / MODEL_FILE)
        for name in bundle_files(manifest):
            self._put_once(self._bundles, self._bundle_key(version, name), directory / name)
        self._put_once(self._bundles, self._bundle_key(version, MANIFEST), directory / MANIFEST)
        return sha256_file(directory / MANIFEST)

    def fetch_bundle(self, version: str, dest: Path) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        raw = self._get(self._bundles, self._bundle_key(version, MANIFEST))
        if raw is None:
            raise BundleError(f"s3://{self._bundles}/{self._bundle_key(version, MANIFEST)} is missing")
        (dest / MANIFEST).write_bytes(raw)
        wanted = [(self._models, self._model_key(version), MODEL_FILE)]
        wanted += [(self._bundles, self._bundle_key(version, name), name) for name in bundle_files(parse_manifest(raw))]
        for bucket, key, name in wanted:
            data = self._get(bucket, key)
            if data is None:
                raise BundleError(f"s3://{bucket}/{key} is missing")
            (dest / name).write_bytes(data)
        verify_bundle(dest)
        return dest

    def freeze_training_data(self, version: str, path: Path, expected_digest: str) -> str:
        """Write the verified Parquet extract once beside the immutable serving bundle."""
        import pandas as pd
        try:
            from training.lineage import dataset_digest
        except ImportError:  # the minimal promoter image ships this module as /app/lineage.py
            from lineage import dataset_digest

        frame = pd.read_parquet(path)
        actual = dataset_digest(frame)
        if actual != expected_digest:
            raise ConflictError(f"training data digest mismatch: expected {expected_digest}, got {actual}")
        key = f"{self._model}/{version}/lineage/training.parquet"
        if not self._get(self._bundles, key):
            self._put_once(self._bundles, key, path)
        return f"s3://{self._bundles}/{key}"

    def get_config(self) -> str | None:
        data = self._get(self._models, f"{self._model}/config.pbtxt")
        return None if data is None else data.decode("utf-8")

    def put_config(self, text: str) -> None:
        self._s3.put_object(Bucket=self._models, Key=f"{self._model}/config.pbtxt", Body=text.encode("utf-8"))


def _is_missing(exc: Exception) -> bool:
    response = getattr(exc, "response", None) or {}
    code = str(response.get("Error", {}).get("Code", ""))
    return code in ("NoSuchKey", "404", "NotFound")
