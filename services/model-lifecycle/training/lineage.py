"""Local lineage helpers for reproducible training data snapshots.

The frame handled here is the selected, de-identified model input plus target. It
never includes the source entity key. Staging and freezing are filesystem backed
so the same contract can be exercised in the synthetic lab without object-store
credentials.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import time

import pandas as pd


class LineageError(ValueError):
    """Training data cannot be staged or does not match its recorded digest."""


def canonical_frame_bytes(frame: pd.DataFrame) -> bytes:
    """Serialize columns in contract order and rows deterministically."""
    if frame.columns.has_duplicates:
        raise LineageError("lineage frame contains duplicate columns")
    ordered = frame.copy()
    ordered = ordered.reindex(sorted(ordered.columns), axis=1)
    # JSON's sorted row representation makes the digest independent of source row
    # order, while retaining nulls and the values used by the model.
    rows = ordered.sort_values(list(ordered.columns), kind="mergesort", na_position="first")
    payload = rows.to_json(orient="records", date_format="iso", double_precision=15)
    return payload.encode("utf-8")


def dataset_digest(frame: pd.DataFrame) -> str:
    return "sha256:" + hashlib.sha256(canonical_frame_bytes(frame)).hexdigest()


def data_profile(frame: pd.DataFrame) -> dict:
    """Small per-column profile; categorical values are represented by top counts."""
    features = {}
    for column in frame.columns:
        series = frame[column]
        entry = {"type": "num" if pd.api.types.is_numeric_dtype(series) else "cat",
                 "count": int(series.notna().sum()),
                 "null_rate": float(series.isna().mean())}
        if entry["type"] == "num":
            values = pd.to_numeric(series, errors="coerce")
            entry.update({
                "mean": float(values.mean()) if values.notna().any() else None,
                "std": float(values.std()) if values.notna().any() else None,
                "min": float(values.min()) if values.notna().any() else None,
                "max": float(values.max()) if values.notna().any() else None,
                "quantiles": {f"p{q:02d}": float(values.quantile(q / 100))
                              for q in (5, 50, 95) if values.notna().any()},
            })
        else:
            entry["top"] = {str(k): float(v / max(len(series), 1))
                            for k, v in series.value_counts(dropna=True).head(5).items()}
        features[str(column)] = entry
    return {"rows": int(len(frame)), "columns": int(frame.shape[1]), "features": features}


FORBIDDEN_COLUMNS = frozenset({"SK_ID_CURR", "SK_ID_BUREAU", "SK_ID_PREV"})


def _refuse_identifiers(frame: pd.DataFrame) -> None:
    direct = sorted(FORBIDDEN_COLUMNS.intersection(map(str, frame.columns)))
    if direct:
        raise LineageError(f"staged model frame contains forbidden columns: {direct}")


def stage_holdout(frame: pd.DataFrame, directory: str | Path) -> dict:
    """Write the held-out test frame (model inputs plus TARGET, no ids) as holdout.parquet; return its digest entry.

    Reporting scores the champion on it (ADR-0016: the digest is recorded in lineage.json next to the training
    frame's, so the evidence of what the model was measured on is as reproducible as what it was trained on)."""
    _refuse_identifiers(frame)
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(root / "holdout.parquet", index=False)
    return {"digest": dataset_digest(frame), "rows": len(frame), "columns": len(frame.columns),
            "staged_frame": "holdout.parquet"}


def stage_frame(frame: pd.DataFrame, directory: str | Path) -> dict:
    """Write one run's staged Parquet and metadata, refusing unsafe identifier columns."""
    _refuse_identifiers(frame)
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    data_path = root / "training.parquet"
    frame.to_parquet(data_path, index=False)
    lineage = {"schema": 1, "dataset": {"digest": dataset_digest(frame), "rows": len(frame),
                "columns": len(frame.columns)}, "staged_frame": "training.parquet"}
    (root / "lineage.json").write_text(json.dumps(lineage, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    (root / "profile.json").write_text(json.dumps(data_profile(frame), sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return lineage


def freeze_staged_frame(staging: str | Path, frozen: str | Path, expected_digest: str) -> Path:
    """Copy a staged extract to a write-once location after verifying its digest."""
    source = Path(staging) / "training.parquet"
    if not source.is_file():
        raise LineageError("staged training frame is missing")
    frame = pd.read_parquet(source)
    actual = dataset_digest(frame)
    if actual != expected_digest:
        raise LineageError(f"training data digest mismatch: expected {expected_digest}, got {actual}")
    destination = Path(frozen)
    destination.mkdir(parents=True, exist_ok=True)
    target = destination / "training.parquet"
    if target.exists():
        existing = pd.read_parquet(target)
        if dataset_digest(existing) != expected_digest:
            raise LineageError("frozen training frame already exists with different content")
        return target
    # exclusive creation prevents concurrent runs from replacing a frozen extract
    with target.open("xb") as stream:
        stream.write(source.read_bytes())
    return target


def expire_staging(root: str | Path, max_age_seconds: float, *, now: float | None = None) -> list[Path]:
    """Delete completed run staging directories older than the configured TTL."""
    if max_age_seconds < 0:
        raise ValueError("max_age_seconds must be non-negative")
    cutoff = (time.time() if now is None else now) - max_age_seconds
    removed = []
    for lineage_file in Path(root).glob("*/lineage.json"):
        run_dir = lineage_file.parent
        if lineage_file.stat().st_mtime < cutoff:
            import shutil
            shutil.rmtree(run_dir)
            removed.append(run_dir)
    return removed
