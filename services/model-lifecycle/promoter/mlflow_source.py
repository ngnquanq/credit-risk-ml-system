"""Desired state: the MLflow registered-model aliases, and the serving artifacts of a version's run."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

CHAMPION = "champion"
CHALLENGER = "challenger"
SERVING_DIR = "serving"
GIT_COMMIT_TAG = "mlflow.source.git.commit"


@dataclass(frozen=True)
class ModelVersion:
    version: str
    run_id: str
    git_commit: str | None = None
    tags: dict = field(default_factory=dict, compare=False)  # model version tags (validation.approved, ...)
    metrics: dict = field(default_factory=dict, compare=False)  # the run's metrics (validation metrics, ...)


@dataclass(frozen=True)
class Desired:
    champion: ModelVersion | None
    challenger: ModelVersion | None


class Source(Protocol):
    def desired(self) -> Desired: ...
    def by_version(self, version: str) -> ModelVersion: ...

    def download(self, version: ModelVersion, dest: Path) -> Path:
        """Download the run's ``serving/`` artifacts into ``dest`` and return the folder holding them."""

    def fetch_manifest(self, version: ModelVersion, dest: Path) -> bytes:
        """Download only manifest.json of the run (to compare with what storage already holds)."""

    def fetch_training_frame(self, version: ModelVersion, dest: Path) -> Path:
        """Download the run's staged lineage Parquet frame."""

    def mark_frozen_extract(self, version: ModelVersion, uri: str) -> None:
        """Record the immutable training extract URI on the registered model version."""


class MlflowSource:
    def __init__(self, model_name: str, tracking_uri: str | None = None, client=None):
        if client is None:
            from mlflow import MlflowClient

            client = MlflowClient(tracking_uri=tracking_uri)
        self._client = client
        self._model = model_name

    def _alias(self, alias: str) -> ModelVersion | None:
        try:
            mv = self._client.get_model_version_by_alias(self._model, alias)
        except Exception as exc:  # MLflow raises RestException with RESOURCE_DOES_NOT_EXIST for an unset alias
            if "RESOURCE_DOES_NOT_EXIST" in str(exc) or "not found" in str(exc).lower():
                return None
            raise
        return self._model_version(mv)

    def _model_version(self, mv) -> ModelVersion:
        commit, metrics, author = None, {}, {}
        try:
            data = self._client.get_run(mv.run_id).data
            commit, metrics = data.tags.get(GIT_COMMIT_TAG), dict(data.metrics)
            # The run's author, so the dual-key gate can refuse an author who signs their own model.
            author = {f"run.{k}": data.tags[k] for k in ("mlflow.user", "trained_by") if data.tags.get(k)}
        except Exception:
            pass  # a run that cannot be read has no metrics, and the validation gate then refuses it
        tags = {**dict(getattr(mv, "tags", None) or {}), **author}
        return ModelVersion(version=str(mv.version), run_id=mv.run_id, git_commit=commit, tags=tags, metrics=metrics)

    def by_version(self, version: str) -> ModelVersion:
        return self._model_version(self._client.get_model_version(self._model, version))

    def desired(self) -> Desired:
        champion = self._alias(CHAMPION)
        challenger = self._alias(CHALLENGER)
        if champion and challenger and champion.version == challenger.version:
            challenger = None
        return Desired(champion=champion, challenger=challenger)

    def download(self, version: ModelVersion, dest: Path) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        local = self._client.download_artifacts(version.run_id, SERVING_DIR, str(dest))
        return Path(local)

    def fetch_manifest(self, version: ModelVersion, dest: Path) -> bytes:
        dest.mkdir(parents=True, exist_ok=True)
        local = self._client.download_artifacts(version.run_id, f"{SERVING_DIR}/manifest.json", str(dest))
        return Path(local).read_bytes()

    def fetch_training_frame(self, version: ModelVersion, dest: Path) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        local = self._client.download_artifacts(version.run_id, "staging/training.parquet", str(dest))
        return Path(local)

    def mark_frozen_extract(self, version: ModelVersion, uri: str) -> None:
        self._client.set_model_version_tag(self._model, version.version, "frozen_extract_uri", uri)
