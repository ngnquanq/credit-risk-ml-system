"""Triton over HTTP (KServe v2 protocol plus the model repository extension).

Inputs and outputs are those of the FIL backend configured in ``render_config``:
    input__0         FP32 [n, n_features]
    output__0        FP32 [n, 2]             class probabilities, column 1 is P(default)
    treeshap_output  FP32 [n, n_features+1]  per-feature SHAP in margin space, last column is the bias
"""

from __future__ import annotations

from copy import copy
import time
from typing import Callable, Protocol, Sequence

import numpy as np

INPUT = "input__0"
PROBA = "output__0"
SHAP = "treeshap_output"


class TritonError(RuntimeError):
    """Triton is unreachable, refused a request, or a model version did not become ready."""


class Triton(Protocol):
    def for_model(self, model: str) -> Triton: ...
    def load(self) -> None: ...
    def unload(self) -> None: ...
    def version_ready(self, version: str) -> bool: ...
    def wait_ready(self, versions: Sequence[str]) -> None: ...
    def infer(self, version: str, matrix: np.ndarray) -> tuple[np.ndarray, np.ndarray | None]: ...


def render_config(model: str, n_features: int, versions: Sequence[str], device: str) -> str:
    """config.pbtxt for a model that serves exactly ``versions``."""
    ordered = sorted({int(v) for v in versions})
    if not ordered:
        raise ValueError("config.pbtxt needs at least one version")
    kind = {"gpu": "KIND_GPU", "cpu": "KIND_CPU"}[device]
    return f'''name: "{model}"
backend: "fil"
max_batch_size: 1024
default_model_filename: "xgboost.ubj"
input [{{ name: "{INPUT}" data_type: TYPE_FP32 dims: [ {n_features} ] }}]
output [{{ name: "{PROBA}" data_type: TYPE_FP32 dims: [ 2 ] }},
        {{ name: "{SHAP}" data_type: TYPE_FP32 dims: [ {n_features + 1} ] }}]
version_policy: {{ specific: {{ versions: [{", ".join(str(v) for v in ordered)}] }} }}
instance_group [{{ count: 1 kind: {kind} }}]
parameters [{{ key: "model_type" value: {{ string_value: "xgboost_ubj" }} }},
            {{ key: "output_class" value: {{ string_value: "true" }} }},
            {{ key: "predict_proba" value: {{ string_value: "true" }} }},
            {{ key: "threshold" value: {{ string_value: "0.5" }} }}]
dynamic_batching {{ max_queue_delay_microseconds: 200 }}
'''


class HttpTriton:
    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        timeout: float = 30.0,
        load_timeout: float = 120.0,
        session=None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if session is None:
            import requests

            session = requests.Session()
        self._http = session
        self._base = base_url.rstrip("/")
        self._model = model
        self._timeout = timeout
        self._load_timeout = load_timeout
        self._sleep = sleep

    def for_model(self, model: str) -> HttpTriton:
        client = copy(self)
        client._model = model
        return client

    def _call(self, method: str, path: str, **kwargs):
        try:
            return self._http.request(method, self._base + path, timeout=self._timeout, **kwargs)
        except Exception as exc:
            raise TritonError(f"{method} {path}: {exc}") from exc

    def load(self) -> None:
        response = self._call("POST", f"/v2/repository/models/{self._model}/load", data=b"")
        if response.status_code != 200:
            raise TritonError(f"load {self._model}: HTTP {response.status_code} {response.text[:300]}")

    def unload(self) -> None:
        response = self._call("POST", f"/v2/repository/models/{self._model}/unload", data=b"")
        if response.status_code != 200:
            raise TritonError(f"unload {self._model}: HTTP {response.status_code} {response.text[:300]}")

    def version_ready(self, version: str) -> bool:
        response = self._call("GET", f"/v2/models/{self._model}/versions/{version}/ready")
        return response.status_code == 200

    def wait_ready(self, versions: Sequence[str]) -> None:
        deadline = time.monotonic() + self._load_timeout
        pending = list(versions)
        while True:
            pending = [v for v in pending if not self.version_ready(v)]
            if not pending:
                return
            if time.monotonic() >= deadline:
                raise TritonError(f"versions not ready after {self._load_timeout:.0f}s: {pending}")
            self._sleep(1.0)

    def infer(self, version: str, matrix: np.ndarray) -> tuple[np.ndarray, np.ndarray | None]:
        x = np.ascontiguousarray(matrix, dtype=np.float32)
        body = {
            "inputs": [{"name": INPUT, "shape": list(x.shape), "datatype": "FP32", "data": x.reshape(-1).tolist()}],
            "outputs": [{"name": PROBA}, {"name": SHAP}],
        }
        response = self._call("POST", f"/v2/models/{self._model}/versions/{version}/infer", json=body)
        if response.status_code != 200:
            raise TritonError(f"infer v{version}: HTTP {response.status_code} {response.text[:300]}")
        outputs = {o["name"]: o for o in response.json().get("outputs", [])}
        if PROBA not in outputs:
            raise TritonError(f"infer v{version}: response has no {PROBA}")
        n = x.shape[0]
        proba = np.asarray(outputs[PROBA]["data"], dtype=np.float64).reshape(n, -1)
        shap = None
        if SHAP in outputs:
            shap = np.asarray(outputs[SHAP]["data"], dtype=np.float64).reshape(n, -1)
        return proba, shap
