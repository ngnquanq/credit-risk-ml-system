"""Evaluate TabPFN v2 on the complete, fixed holdout."""

import argparse
import hashlib
import json
import time
from importlib.metadata import version
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score
from sklearn.model_selection import train_test_split
from tabpfn import TabPFNClassifier


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("holdout", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--context", type=int, default=2000)
    parser.add_argument("--validation", action="store_true")
    args = parser.parse_args()

    with args.data.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    frame = pd.read_csv(args.data).set_index("SK_ID_CURR", verify_integrity=True)
    target = frame.pop("TARGET")
    inputs = frame.drop(columns="CODE_GENDER")
    holdout = pd.read_csv(args.holdout)["SK_ID_CURR"]
    dev = inputs.index.difference(holdout, sort=False)
    evaluate = holdout
    if args.validation:
        dev, evaluation_pool = train_test_split(
            dev, test_size=0.2, stratify=target.loc[dev], random_state=42
        )
        evaluate, _ = train_test_split(
            evaluation_pool, train_size=10000, stratify=target.loc[evaluation_pool], random_state=43
        )
    train, _ = train_test_split(
        dev, train_size=args.context, stratify=target.loc[dev], random_state=42
    )
    x_train, x_eval = inputs.loc[train], inputs.loc[evaluate]
    y_train, y_eval = target.loc[train], target.loc[evaluate]
    categories = x_train.select_dtypes(include="object").columns
    encoded_train, encoded_eval = x_train.copy(), x_eval.copy()
    for name in categories:
        levels = pd.Index(x_train[name].dropna().unique()).sort_values()
        encoded_train[name] = pd.Categorical(x_train[name], categories=levels)
        encoded_eval[name] = pd.Categorical(x_eval[name], categories=levels)
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA unavailable")

    report = {
        "source_sha256": digest, "features": inputs.shape[1],
        "train_rows": len(train), "evaluation_rows": len(evaluate),
        "train_positive": int(y_train.sum()), "evaluation_positive": int(y_eval.sum()),
        "device": torch.cuda.get_device_name(), "models": {},
        "versions": {name: version(name) for name in ("tabpfn", "torch", "scikit-learn", "pandas")},
    }
    estimator = TabPFNClassifier(
        device="cuda", n_estimators=2, random_state=42, fit_mode="fit_with_cache",
        categorical_features_indices=[inputs.columns.get_loc(name) for name in categories],
    )
    start = time.monotonic()
    estimator.fit(encoded_train, y_train)
    fit_seconds = time.monotonic() - start
    start = time.monotonic()
    chunks = []
    for offset in range(0, len(encoded_eval), 1024):
        chunks.append(estimator.predict_proba(encoded_eval.iloc[offset:offset + 1024])[:, 1])
        print(f"Scored {min(offset + 1024, len(encoded_eval))}/{len(encoded_eval)}", flush=True)
    probabilities = np.concatenate(chunks)
    report["models"]["tabpfn_v2"] = {
        "roc_auc": roc_auc_score(y_eval, probabilities),
        "average_precision": average_precision_score(y_eval, probabilities),
        "brier": brier_score_loss(y_eval, probabilities),
        "fit_seconds": round(fit_seconds, 3),
        "predict_seconds": round(time.monotonic() - start, 3),
        "peak_vram_mib": round(torch.cuda.max_memory_allocated() / 1024**2, 1),
    }
    args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
