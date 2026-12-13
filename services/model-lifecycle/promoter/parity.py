"""The parity gate: the model Triton serves must reproduce what training saw, row for row."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from preprocessing import transform

from promoter.bundle import GOLDEN, ORDER, PARAMS
from promoter.triton import Triton, TritonError

MATRIX_PREFIX = "x__"


class ParityError(RuntimeError):
    def __init__(self, reason: str, detail: str):
        super().__init__(f"{reason}: {detail}")
        self.reason = reason


@dataclass(frozen=True)
class ParityResult:
    rows: int
    max_abs_diff: float  # |P(default) from Triton - P(default) from training|
    max_margin_diff: float | None  # |sum of the treeshap row - training margin|


def check_parity(
    bundle: Path,
    triton: Triton,
    version: str,
    *,
    tolerance: float,
    shap_tolerance: float,
    batch_rows: int = 512,
) -> ParityResult:
    params = json.loads((bundle / PARAMS).read_text(encoding="utf-8"))
    order = json.loads((bundle / ORDER).read_text(encoding="utf-8"))
    golden = pd.read_parquet(bundle / GOLDEN)

    if golden.empty:
        raise ParityError("empty_golden", "golden.parquet has no rows")

    # 1. The serving preprocessing reproduces the training matrix exactly.
    matrix = transform(params, golden[order])
    stored = golden[[MATRIX_PREFIX + c for c in order]].to_numpy(dtype=np.float32)
    if not np.array_equal(matrix, stored):
        bad = int(np.argmax(np.any(matrix != stored, axis=1)))
        raise ParityError("preprocessing_mismatch", f"golden row {bad} differs between transform() and the stored matrix")

    # 2. Triton reproduces the training probability and margin.
    expected_p = golden["proba"].to_numpy(dtype=np.float64)
    expected_m = golden["margin"].to_numpy(dtype=np.float64)
    worst = 0.0
    worst_margin: float | None = None
    for start in range(0, len(stored), batch_rows):
        chunk = stored[start : start + batch_rows]
        try:
            proba, shap = triton.infer(version, chunk)
        except TritonError as exc:
            raise ParityError("triton_infer_failed", str(exc)) from exc
        if proba.shape != (len(chunk), 2):
            raise ParityError("unexpected_output", f"output__0 shape {proba.shape}, expected {(len(chunk), 2)}")
        worst = max(worst, float(np.max(np.abs(proba[:, 1] - expected_p[start : start + batch_rows]))))
        if shap is None or shap.shape != (len(chunk), len(order) + 1):
            got = None if shap is None else shap.shape
            raise ParityError("unexpected_output", f"treeshap_output shape {got}, expected {(len(chunk), len(order) + 1)}")
        diff = float(np.max(np.abs(shap.sum(axis=1) - expected_m[start : start + batch_rows])))
        worst_margin = diff if worst_margin is None else max(worst_margin, diff)
    if not worst <= tolerance:
        raise ParityError("probability_mismatch", f"max |p_triton - p_train| = {worst:.3g} > {tolerance:.3g}")
    if worst_margin is not None and not worst_margin <= shap_tolerance:
        raise ParityError("shap_mismatch", f"max |sum(shap) - margin| = {worst_margin:.3g} > {shap_tolerance:.3g}")
    return ParityResult(rows=len(stored), max_abs_diff=worst, max_margin_diff=worst_margin)
