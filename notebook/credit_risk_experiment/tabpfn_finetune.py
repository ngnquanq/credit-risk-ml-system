"""Compare original and fine-tuned TabPFN v2, then score the validation winner."""

import argparse
import hashlib
import json
import logging
import time
from importlib.metadata import version
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score
from sklearn.model_selection import train_test_split
from tabpfn import TabPFNClassifier
from tabpfn.constants import ModelVersion
from tabpfn.finetuning import FinetunedTabPFNClassifier

from purchase_history import evaluate_purchase_history


def sample(ids, target, size, seed):
    chosen, _ = train_test_split(ids, train_size=size, stratify=target.loc[ids], random_state=seed)
    return chosen


def score(model, features, target, *, purchase_data=None):
    start = time.monotonic()
    batches = [model.predict_proba(features.iloc[i:i + 1024])[:, 1]
               for i in range(0, len(features), 1024)]
    probabilities = np.concatenate(batches)
    metrics = dict(roc_auc=roc_auc_score(target, probabilities),
                average_precision=average_precision_score(target, probabilities),
                brier=brier_score_loss(target, probabilities),
                prediction_seconds=round(time.monotonic() - start, 2))
    if purchase_data is not None:
        return metrics, evaluate_purchase_history(purchase_data, target, probabilities)
    return metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "holdout", "checkpoint", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--full-train", action="store_true")
    parser.add_argument("--epochs", type=int, default=2)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    frame = pd.read_csv(args.data).set_index("SK_ID_CURR", verify_integrity=True)
    target = frame.pop("TARGET")
    features = frame.drop(columns="CODE_GENDER")
    holdout = pd.read_csv(args.holdout)["SK_ID_CURR"]
    dev = features.index.difference(holdout, sort=False)
    train_pool, evaluation_pool = train_test_split(
        dev, test_size=.2, stratify=target.loc[dev], random_state=42)
    context = sample(train_pool, target, 8000, 42)
    # Reserve distinct development rows for epoch selection and candidate selection.
    selection = sample(evaluation_pool, target, 10000, 43)
    early = sample(pd.Index(evaluation_pool).difference(selection), target, 2048, 44)
    fit_ids = train_pool if args.full_train else context
    categories = features.select_dtypes(include="object").columns
    for name in categories:
        levels = pd.Index(features.loc[fit_ids, name].dropna().unique()).sort_values()
        features[name] = pd.Categorical(features[name], categories=levels)
    kwargs = dict(model_path=args.checkpoint, categorical_features_indices=[
        features.columns.get_loc(name) for name in categories
    ])
    def checksum(path):
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    result = dict(data_sha256=checksum(args.data), checkpoint_sha256=checksum(args.checkpoint),
                  tabpfn=version("tabpfn"), torch=version("torch"),
                  device=torch.cuda.get_device_name(), context_rows=len(context),
                  epoch_validation_rows=len(early), selection_rows=len(selection),
                  holdout_rows=len(holdout), epochs=args.epochs, learning_rate=1e-5,
                  training_rows=len(fit_ids),
                  training_episode_rows=256)
    original = TabPFNClassifier(device="cuda", fit_mode="fit_with_cache",
                               n_estimators=2, random_state=42, **kwargs)
    original.fit(features.loc[context], target.loc[context])
    result["original_candidate"] = score(original, features.loc[selection], target.loc[selection])
    del original
    torch.cuda.empty_cache()
    tuned = FinetunedTabPFNClassifier(
        device="cuda", model_version=ModelVersion.V2, epochs=args.epochs, learning_rate=1e-5,
        n_finetune_ctx_plus_query_samples=256, n_inference_subsample_samples=8000,
        n_estimators_finetune=1, n_estimators_validation=1,
        n_estimators_final_inference=2, random_state=42, extra_classifier_kwargs=kwargs,
        use_activation_checkpointing=True,
    )
    start = time.monotonic()
    tuned.fit(features.loc[fit_ids], target.loc[fit_ids], X_val=features.loc[early],
              y_val=target.loc[early], output_dir=args.output.parent / "checkpoints")
    result["fine_tuning_seconds"] = round(time.monotonic() - start, 2)
    result["fine_tuned_candidate"] = score(tuned, features.loc[selection], target.loc[selection])
    result["winner"] = max(("original_candidate", "fine_tuned_candidate"),
                           key=lambda name: result[name]["roc_auc"])
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    if result["winner"] == "original_candidate":
        del tuned
        torch.cuda.empty_cache()
        winner = TabPFNClassifier(device="cuda", fit_mode="fit_with_cache",
                                  n_estimators=2, random_state=42, **kwargs)
        winner.fit(features.loc[context], target.loc[context])
    else:
        saved = next((args.output.parent / "checkpoints").glob("checkpoint_*_best.pth"), None)
        winner = tuned
        if saved is not None:
            cache_options = {}
            if args.full_train:
                cache_options = dict(
                    ignore_pretraining_limits=True,
                    inference_config={
                        "SUBSAMPLE_SAMPLES": 8000,
                        "ENABLE_GPU_PREPROCESSING": False,
                        "TRANSFORM_TEXT": False,
                        "TRANSFORM_DATES": False,
                    },
                )
            cached = TabPFNClassifier(
                device="cuda", fit_mode="fit_with_cache", n_estimators=2, random_state=42,
                **{**kwargs, "model_path": saved}, **cache_options,
            )
            cached.fit(features.loc[fit_ids], target.loc[fit_ids])
            checked = score(cached, features.loc[selection], target.loc[selection])
            if abs(checked["roc_auc"] - result["fine_tuned_candidate"]["roc_auc"]) <= 0.0001:
                result["cached_validation"] = checked
                winner = cached
    if args.full_train:
        result["holdout"], result["purchase_history"] = score(
            winner, features.loc[holdout], target.loc[holdout], purchase_data=args.data.parent,
        )
    else:
        result["holdout"] = score(winner, features.loc[holdout], target.loc[holdout])
    args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
