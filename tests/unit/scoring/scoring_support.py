"""Helpers for the scoring tests: an in-memory bundle store, a fake Triton and fake Feast.

No network: bundles are built with the real ``preprocessing`` library and hashed the way
``serving_export`` does, so verification runs on real bytes.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any, Optional

import numpy as np
import pandas as pd
import yaml
import asyncio

import httpx

import preprocessing
from scoring.app import create_app
from scoring.bundles import Bundle
from scoring.config import ScoringSettings
from scoring.triton import TritonResult

FEATURES = ["EXT_SOURCE_1", "AMT_CREDIT", "CODE_X"]
REASONS = {"EXT_SOURCE_1": "EXT_SCORE_LOW", "AMT_CREDIT": "CREDIT_AMOUNT_HIGH"}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def logit(p: float) -> float:
    return math.log(p / (1 - p))


def additive_shap(probability: float, weights: list[float]) -> np.ndarray:
    """A treeshap row (one value per feature, bias last) that sums to logit(probability)."""
    margin = logit(probability)
    return np.array([*weights, margin - sum(weights)], dtype=np.float64)


class AppClient:
    """Calls the ASGI app in-process. (Starlette's TestClient needs an httpx older than some installs have.)"""

    def __init__(self, app) -> None:
        self._app = app

    def request(self, method: str, path: str, **kwargs) -> httpx.Response:
        async def go() -> httpx.Response:
            transport = httpx.ASGITransport(app=self._app)
            async with httpx.AsyncClient(transport=transport, base_url="http://scoring") as client:
                return await client.request(method, path, **kwargs)

        return asyncio.run(go())

    def post(self, path: str, **kwargs) -> httpx.Response:
        return self.request("POST", path, **kwargs)

    def get(self, path: str, **kwargs) -> httpx.Response:
        return self.request("GET", path, **kwargs)


class DictStore:
    """Bundle store over a dict {(version, name): bytes}."""

    def __init__(self) -> None:
        self.files: dict[tuple[str, str], bytes] = {}
        self.reads: list[tuple[str, str]] = []

    def read(self, version: str, name: str) -> bytes:
        self.reads.append((version, name))
        return self.files[(version, name)]

    def read_at(self, uri: str, name: str) -> bytes:
        return self.read(uri, name)

    def put_bundle(self, version: str, *, feature_set: str = "fs-sha", features=FEATURES) -> str:
        """Write a valid bundle; returns the sha256 of its manifest (what the routing file carries)."""
        frame = pd.DataFrame({
            "EXT_SOURCE_1": [0.1, 0.4, 0.8, 0.5],
            "AMT_CREDIT": [1000.0, 2000.0, 3000.0, 2500.0],
            "CODE_X": ["a", "b", "a", "b"],
        })
        params = preprocessing.fit(frame, {
            "num_other": [f for f in features if f != "CODE_X"],
            "cat": [f for f in features if f == "CODE_X"],
        })
        blobs = {
            "preprocess.json": json.dumps(params, sort_keys=True).encode(),
            "feature_order.json": json.dumps(params["feature_order"]).encode(),
            "reason_map.json": json.dumps(REASONS).encode(),
            "feast_metadata.yaml": yaml.safe_dump({
                "feature_set_sha256": feature_set,
                "selected_features": features,
                "feature_mapping": {f.lower(): f for f in features},
            }).encode(),
        }
        for name in ("xgboost.ubj", "golden.parquet", "score_bins.json"):
            blobs.setdefault(name, b"{}")
        manifest = {
            "bundle_schema_version": 1,
            "feature_set_sha256": feature_set,
            "preprocess_params_sha256": preprocessing.params_digest(params),
            "n_features": len(features),
            "files": {name: sha(data) for name, data in blobs.items()},
        }
        manifest_bytes = json.dumps(manifest).encode()
        for name, data in blobs.items():
            self.files[(version, name)] = data
        self.files[(version, "manifest.json")] = manifest_bytes
        return sha(manifest_bytes)


class FakeTriton:
    """Per-version behaviour: a TritonResult to return, or an Exception to raise."""

    def __init__(self) -> None:
        self.behaviour: dict[str, Any] = {}
        self.calls: list[dict] = []

    def set(self, version: str, probability: Optional[float] = None, weights: Optional[list[float]] = None,
            shap: Optional[np.ndarray] = None, error: Optional[Exception] = None) -> None:
        if error is not None:
            self.behaviour[version] = error
            return
        if shap is None and weights is not None:
            shap = additive_shap(probability, weights)
        self.behaviour[version] = TritonResult(probability, shap)

    def infer(
        self, version: str, matrix: np.ndarray, timeout_s: float, want_shap: bool = True, *, model: str = "credit_risk",
    ) -> TritonResult:
        self.calls.append({"version": version, "matrix": matrix, "timeout_s": timeout_s, "want_shap": want_shap, "model": model})
        outcome = self.behaviour[version]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeFeatures:
    def __init__(self) -> None:
        self.values: dict[str, Any] = {"EXT_SOURCE_1": 0.3, "AMT_CREDIT": 1500.0, "CODE_X": "a"}
        self.error: Optional[Exception] = None
        self.fetches: list[dict] = []

    def resolve(self, bundle: Bundle) -> dict[str, str]:
        return {f"view:{c.lower()}": c for c in bundle.feature_order}

    def fetch(self, columns_by_ref, sk_id_curr):
        self.fetches.append(dict(columns_by_ref))
        if self.error:
            raise self.error
        return {column: self.values.get(column) for column in columns_by_ref.values()}


class Env:
    def __init__(self, tmp_path: Path) -> None:
        self.routing_path = tmp_path / "routing.json"
        self.store = DictStore()
        self.triton = FakeTriton()
        self.features = FakeFeatures()
        self.settings = ScoringSettings(routing_path=str(self.routing_path), bundle_retry_seconds=0.0)
        self.client: AppClient

    def route(self, champion: Optional[str], challenger: Optional[str] = None, *, manifests: Optional[dict] = None) -> None:
        versions = [v for v in (champion, challenger) if v]
        shas = manifests if manifests is not None else {v: self.manifest_sha(v) for v in versions}
        self.routing_path.write_text(json.dumps({
            "model": "credit_risk", "champion": champion, "challenger": challenger, "previous": None,
            "updated_at": "2026-01-01T00:00:00Z", "manifests": shas,
        }))

    def manifest_sha(self, version: str) -> str:
        if (version, "manifest.json") not in self.store.files:
            return self.store.put_bundle(version)
        return sha(self.store.files[(version, "manifest.json")])

    def build(self) -> AppClient:
        from scoring.registry import ModelRegistry
        from scoring.routing import RoutingWatcher

        self.registry = ModelRegistry(RoutingWatcher(self.routing_path), self.store, self.features, retry_seconds=0.0)
        app = create_app(self.settings, registry=self.registry, features=self.features, triton=self.triton)
        self.registry.refresh()
        self.client = AppClient(app)
        return self.client

    def score(self, sk_id: Any = 100001, headers: Optional[dict] = None):
        return self.client.post("/v1/score-by-id", json={"sk_id_curr": sk_id}, headers=headers or {})
