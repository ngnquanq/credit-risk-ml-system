"""Evaluation protocol for the ROC-AUC goal: one sealed set, scored on the record.

Why: the first holdout (holdout_ids.csv, 61,503 rows) was scored after nearly every change, so
picking the best of many runs by it overstates the true AUC. From now on:

- ``dev``     = every labelled row except ``sealed``. All fitting and every choice (features,
                hyperparameters, blend weights, thresholds) uses cross-validation on dev only.
- ``sealed``  = a fresh stratified 20 percent of the *original dev rows*, never used by any new
                experiment until a milestone. The old holdout stays burned: it can still be reported
                as "the earlier holdout", never as the final number.
- Every scoring of ``sealed`` is appended to ``sealed_log.jsonl`` with the git commit, the feature
                hash and the CV score it was chosen with. A milestone name can be scored once;
                a second attempt raises, so the log shows how many looks were taken.
- Target-derived features (target encodings, neighbour target means) are computed out-of-fold
                inside each training fold, never from validation or sealed rows.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import time
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import StratifiedKFold, train_test_split

SEED = 20261123
N_FOLDS = 5
HERE = Path(__file__).resolve().parent


def split_ids(table: pd.DataFrame, old_holdout_ids: pd.Series, out: Path) -> tuple[pd.Index, pd.Index]:
    """(dev, sealed) row positions. Written once; later calls reuse the files so the split cannot drift."""
    dev_file, sealed_file = out / "dev_ids.csv", out / "sealed_ids.csv"
    ids = table["SK_ID_CURR"]
    if dev_file.exists() and sealed_file.exists():
        dev_ids, sealed_ids = pd.read_csv(dev_file)["SK_ID_CURR"], pd.read_csv(sealed_file)["SK_ID_CURR"]
    else:
        pool = table.index[~ids.isin(old_holdout_ids)]
        dev_pos, sealed_pos = train_test_split(
            pool, test_size=0.2, random_state=SEED, stratify=table.loc[pool, "TARGET"]
        )
        dev_ids, sealed_ids = ids.loc[dev_pos], ids.loc[sealed_pos]
        pd.DataFrame({"SK_ID_CURR": dev_ids}).to_csv(dev_file, index=False)
        pd.DataFrame({"SK_ID_CURR": sealed_ids}).to_csv(sealed_file, index=False)
    assert not set(dev_ids) & set(sealed_ids), "dev and sealed overlap"
    assert not set(sealed_ids) & set(old_holdout_ids), "sealed overlaps the burned holdout"
    return table.index[ids.isin(dev_ids)], table.index[ids.isin(sealed_ids)]


def folds(target: pd.Series):
    return StratifiedKFold(n_splits=N_FOLDS, shuffle=True, random_state=SEED).split(target, target)


def _commit() -> str:
    try:
        return subprocess.check_output(["git", "-C", str(HERE), "rev-parse", "--short", "HEAD"], text=True).strip()
    except Exception:
        return "unknown"


def score_sealed(milestone: str, y_sealed, pred_sealed, *, cv_auc: float, features_hash: str, note: str = "",
                 log: Path | None = None) -> float:
    """AUC on the sealed set, once per milestone, recorded with the CV score the model was chosen by."""
    log = log or HERE / "sealed_log.jsonl"
    seen = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    if any(entry["milestone"] == milestone for entry in seen):
        raise RuntimeError(f"milestone {milestone!r} was already scored on the sealed set; pick a new milestone "
                           f"(and accept that it is another look, number {len(seen) + 1})")
    auc = float(roc_auc_score(y_sealed, pred_sealed))
    entry = {"look": len(seen) + 1, "milestone": milestone, "sealed_auc": auc, "cv_auc": cv_auc,
             "gap_cv_minus_sealed": cv_auc - auc, "features_hash": features_hash, "commit": _commit(),
             "rows": int(len(y_sealed)), "note": note, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    with log.open("a") as fh:
        fh.write(json.dumps(entry) + "\n")
    return auc


def features_hash(columns) -> str:
    return hashlib.sha256("\n".join(sorted(map(str, columns))).encode()).hexdigest()[:16]


def oof_target_encode(train_values: pd.Series, train_target: pd.Series, apply_values: pd.Series,
                      *, n_splits: int = 5, smoothing: float = 20.0) -> tuple[pd.Series, pd.Series]:
    """Smoothed target mean per category: out-of-fold for training rows, full-train for new rows.

    Returns (encoded_train, encoded_apply). Never pass validation or sealed targets in.
    """
    prior = train_target.mean()
    encoded = pd.Series(np.nan, index=train_values.index)
    for fit_rows, apply_rows in StratifiedKFold(n_splits, shuffle=True, random_state=SEED).split(
            train_values, train_target):
        stats = train_target.iloc[fit_rows].groupby(train_values.iloc[fit_rows]).agg(["sum", "count"])
        mapped = train_values.iloc[apply_rows].map((stats["sum"] + prior * smoothing) / (stats["count"] + smoothing))
        encoded.iloc[apply_rows] = mapped.fillna(prior).to_numpy()
    stats = train_target.groupby(train_values).agg(["sum", "count"])
    out = apply_values.map((stats["sum"] + prior * smoothing) / (stats["count"] + smoothing)).fillna(prior)
    return encoded, out
