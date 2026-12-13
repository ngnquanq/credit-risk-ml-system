"""Triton gRPC client for the FIL model.

One call scores one row with one named model version and returns P(default) and, when asked, the
per-feature SHAP values (``treeshap_output``: one value per feature, then the bias). Any failure
(deadline, connection, bad shape) becomes :class:`TritonError` with a short ``cause``.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from threading import Lock
from typing import Any, Optional, Protocol

import numpy as np

INPUT = "input__0"
PROBABILITY = "output__0"
TREESHAP = "treeshap_output"


class TritonError(Exception):
    def __init__(self, cause: str, detail: str = ""):
        super().__init__(f"{cause}: {detail}" if detail else cause)
        self.cause = cause


@dataclass(frozen=True)
class TritonResult:
    probability: float
    treeshap: Optional[np.ndarray]  # shape (n_features + 1,), bias last; None when not requested/returned


class TritonBackend(Protocol):
    def infer(
        self, version: str, matrix: np.ndarray, timeout_s: float, want_shap: bool, *, model: str | None = None,
    ) -> TritonResult: ...


class TritonScorer:
    def __init__(self, url: str, model: str, client: Any = None):
        self._model = model
        self._url = url
        self._client = client
        self._client_lock = Lock()

    def _get_client(self) -> Any:
        with self._client_lock:
            if self._client is None:
                import tritonclient.grpc as grpcclient

                self._client = grpcclient.InferenceServerClient(url=self._url)
            return self._client

    def close(self) -> None:
        with self._client_lock:
            if self._client is not None:
                self._client.close()
                self._client = None

    def infer(
        self, version: str, matrix: np.ndarray, timeout_s: float, want_shap: bool = True, *, model: str | None = None,
    ) -> TritonResult:
        import tritonclient.grpc as grpcclient

        data = np.ascontiguousarray(matrix, dtype=np.float32)
        tensor = grpcclient.InferInput(INPUT, list(data.shape), "FP32")
        tensor.set_data_from_numpy(data)
        outputs = [grpcclient.InferRequestedOutput(PROBABILITY)]
        if want_shap:
            outputs.append(grpcclient.InferRequestedOutput(TREESHAP))
        try:
            response = self._get_client().infer(
                model_name=model or self._model,
                model_version=str(version),
                inputs=[tensor],
                outputs=outputs,
                client_timeout=timeout_s,
            )
        except Exception as exc:  # grpc deadline, connection refused, model not loaded...
            text = str(exc)
            cause = "timeout" if "deadline" in text.lower() or "timed out" in text.lower() else "triton_error"
            raise TritonError(cause, text[:200]) from exc
        return parse_response(response, want_shap)


def parse_response(response: Any, want_shap: bool) -> TritonResult:
    values = response.as_numpy(PROBABILITY)
    if values is None:
        raise TritonError("bad_response", f"no {PROBABILITY}")
    flat = np.asarray(values, dtype=np.float64).ravel()
    if flat.size == 2:
        probability = float(flat[1])  # [P(no default), P(default)]
    elif flat.size == 1:
        probability = float(flat[0])
    else:
        raise TritonError("bad_response", f"{PROBABILITY} has {flat.size} values")
    if math.isnan(probability) or not 0.0 <= probability <= 1.0:
        raise TritonError("bad_response", f"probability {probability}")
    shap = None
    if want_shap:
        raw = response.as_numpy(TREESHAP)
        if raw is not None:
            shap = np.asarray(raw, dtype=np.float64).ravel()
    return TritonResult(probability, shap)
