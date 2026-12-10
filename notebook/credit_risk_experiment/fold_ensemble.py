"""Compare compact and full credit feature sets with out-of-fold predictions."""

import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score
from sklearn.model_selection import StratifiedKFold

from behavior_features import add_peer_ratios


def redundant_columns(train):
    numeric = train.select_dtypes(include="number")
    sample = numeric.sample(n=min(15000, len(numeric)), random_state=42)
    corr = sample.corr(min_periods=1000).abs()
    missing = numeric.isna()
    dropped = set(train.columns[train.nunique(dropna=False).eq(1)])
    for right, name in enumerate(numeric):
        if name in dropped:
            continue
        for other in corr.index[:right][corr[name].iloc[:right].ge(.995)]:
            if other not in dropped and missing[name].equals(missing[other]):
                dropped.add(name)
                break
    return sorted(dropped)


def evaluate_folds(features, target, dev, holdout, fit_xgb):
    from lightgbm import LGBMClassifier, early_stopping

    names = ("xgboost_full", "xgboost_compact", "lightgbm_compact")
    oof = {name: np.empty(len(dev)) for name in names}
    fitted = []
    folds = StratifiedKFold(n_splits=3, shuffle=True, random_state=42)
    for fold, (fit_rows, score_rows) in enumerate(folds.split(dev, target.loc[dev]), 1):
        train, validation = dev[fit_rows], dev[score_rows]
        data = features.copy()
        add_peer_ratios(data, train)
        dropped = redundant_columns(data.loc[train])
        for column in data.select_dtypes(include="object"):
            levels = pd.Index(data.loc[train, column].dropna().unique()).sort_values()
            data[column] = pd.Categorical(data[column], categories=levels)
        compact = data.drop(columns=dropped)
        models = {
            "xgboost_full": (fit_xgb(data, target, train, validation, 5, 6), data),
            "xgboost_compact": (fit_xgb(compact, target, train, validation, 5, 6), compact),
        }
        lgb = LGBMClassifier(
            objective="binary", metric="auc", n_estimators=2000, learning_rate=.035,
            max_depth=9, num_leaves=63, min_child_samples=140,
            reg_lambda=5, subsample=.8, subsample_freq=1, colsample_bytree=.8,
            n_jobs=8, random_state=42, verbosity=-1,
        )
        lgb.fit(compact.loc[train], target.loc[train],
                eval_set=[(compact.loc[validation], target.loc[validation])],
                callbacks=[early_stopping(70, verbose=False)])
        models["lightgbm_compact"] = lgb, compact
        for name, (model, matrix) in models.items():
            oof[name][score_rows] = model.predict_proba(matrix.loc[validation])[:, 1]
        fitted.append(({name: (model, matrix.loc[holdout]) for name, (model, matrix) in models.items()},
                       {"fold": fold, "train_rows": len(train), "validation_rows": len(validation),
                        "full_features": data.shape[1], "removed_columns": dropped}))
        print(f"Completed fold {fold} with {len(dropped)} removed columns", flush=True)

    blends = {
        **{name: [name] for name in names},
        "compact_blend": ["xgboost_compact", "lightgbm_compact"],
        "three_model_blend": list(names),
    }
    auc = {
        name: roc_auc_score(target.loc[dev], np.mean([oof[member] for member in members], axis=0))
        for name, members in blends.items()
    }
    winner = max(auc, key=auc.get)
    predictions = np.mean([
        models[name][0].predict_proba(models[name][1])[:, 1]
        for models, _ in fitted for name in blends[winner]
    ], axis=0)
    labels = target.loc[holdout]
    return {
        "oof_auc": auc, "selected": winner, "folds": [metadata for _, metadata in fitted],
        "holdout_rows": len(labels), "roc_auc": roc_auc_score(labels, predictions),
        "average_precision": average_precision_score(labels, predictions),
        "brier": brier_score_loss(labels, predictions),
    }
