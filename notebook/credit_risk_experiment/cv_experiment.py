"""5-fold CV on dev for one recipe; out-of-fold predictions are saved for blending.

Nothing here touches the sealed set. Early stopping uses an inner split carved from the *training*
fold, so the validation fold is only ever scored, never used to pick the number of trees.

    python cv_experiment.py <protocol_dir> <name> <model> [--features base|all] [--seeds 1]
        model: xgb | lgb_wide | lgb_dart
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import train_test_split


def fit_predict(kind, X_tr, y_tr, X_es, y_es, X_val, seed):
    """Fit on the training rows, stop early on the inner split, predict the validation rows."""
    if kind == "xgb":
        from xgboost import XGBClassifier

        m = XGBClassifier(device="cuda", tree_method="hist", enable_categorical=True, eval_metric="auc",
                          n_estimators=3000, learning_rate=0.03, max_depth=5, min_child_weight=6,
                          reg_lambda=5, subsample=0.8, colsample_bytree=0.5, max_bin=256, n_jobs=6,
                          random_state=seed, early_stopping_rounds=100)
        m.fit(X_tr, y_tr, eval_set=[(X_es, y_es)], verbose=False)
        return m.predict_proba(X_val)[:, 1], int(m.best_iteration) + 1
    import lightgbm as lgb

    if kind == "lgb_wide":
        # low column fraction + stronger regularisation, as in the published top solutions
        m = lgb.LGBMClassifier(objective="binary", metric="auc", n_estimators=6000, learning_rate=0.02,
                               num_leaves=31, max_depth=-1, min_child_samples=100, reg_lambda=10, reg_alpha=1,
                               subsample=0.8, subsample_freq=1, colsample_bytree=0.2, cat_smooth=100,
                               max_bin=255, n_jobs=8, random_state=seed, verbosity=-1)
    elif kind == "lgb_d5":
        # shallow trees and a column fraction near 0.3: the key settings reported by a top-20 solo solution
        m = lgb.LGBMClassifier(objective="binary", metric="auc", n_estimators=8000, learning_rate=0.015,
                               num_leaves=24, max_depth=5, min_child_samples=100, reg_lambda=10, reg_alpha=1,
                               subsample=0.8, subsample_freq=1, colsample_bytree=0.3, cat_smooth=100,
                               max_bin=255, n_jobs=8, random_state=seed, verbosity=-1)
    elif kind == "lgb_slow":
        m = lgb.LGBMClassifier(objective="binary", metric="auc", n_estimators=12000, learning_rate=0.008,
                               num_leaves=16, max_depth=4, min_child_samples=150, reg_lambda=15, reg_alpha=2,
                               subsample=0.7, subsample_freq=1, colsample_bytree=0.25, cat_smooth=100,
                               max_bin=255, n_jobs=8, random_state=seed, verbosity=-1)
    elif kind == "lgb_dart":
        m = lgb.LGBMClassifier(objective="binary", metric="auc", boosting_type="dart", n_estimators=900,
                               learning_rate=0.05, num_leaves=31, min_child_samples=100, reg_lambda=10,
                               subsample=0.8, subsample_freq=1, colsample_bytree=0.3, drop_rate=0.1, cat_smooth=100,
                               n_jobs=8, random_state=seed, verbosity=-1)
        m.fit(X_tr, y_tr, eval_set=[(X_es, y_es)])
        return m.predict_proba(X_val)[:, 1], m.n_estimators
    else:
        raise SystemExit(f"unknown model {kind}")
    m.fit(X_tr, y_tr, eval_set=[(X_es, y_es)], callbacks=[lgb.early_stopping(150, verbose=False)])
    return m.predict_proba(X_val)[:, 1], int(m.best_iteration_)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("protocol_dir", type=Path)
    ap.add_argument("name")
    ap.add_argument("model")
    ap.add_argument("--features", default="all", choices=["base", "all"])
    ap.add_argument("--matrix", default="matrix.pkl")
    ap.add_argument("--seeds", type=int, default=1)
    a = ap.parse_args()
    sys.path.insert(0, str(a.protocol_dir))
    import protocol as P

    d = pd.read_pickle(a.protocol_dir / a.matrix)
    X = d["features"]
    if a.features == "base":
        X = X[d["base_columns"]]
    y, dev = d["target"], d["dev"]
    Xd, yd = X.loc[dev], y.loc[dev]
    oof = np.zeros(len(dev))
    fold_auc, iters, t0 = [], [], time.time()
    for fold, (tr, va) in enumerate(P.folds(yd), 1):
        pred = np.zeros(len(va))
        for seed in range(a.seeds):
            fit, es = train_test_split(tr, test_size=0.1, random_state=P.SEED + seed, stratify=yd.iloc[tr])
            p, it = fit_predict(a.model, Xd.iloc[fit], yd.iloc[fit], Xd.iloc[es], yd.iloc[es], Xd.iloc[va], seed)
            pred += p / a.seeds
            iters.append(it)
        oof[va] = pred
        fold_auc.append(float(roc_auc_score(yd.iloc[va], pred)))
        print(f"fold {fold} AUC {fold_auc[-1]:.5f}  ({time.time() - t0:.0f}s)", flush=True)
    result = {"name": a.name, "model": a.model, "features": a.features, "n_features": X.shape[1],
              "features_hash": P.features_hash(X.columns), "seeds": a.seeds,
              "oof_auc": float(roc_auc_score(yd, oof)), "fold_auc": fold_auc,
              "fold_auc_std": float(np.std(fold_auc)), "iterations": iters, "dev_rows": len(dev),
              "seconds": round(time.time() - t0)}
    out = a.protocol_dir / "runs"
    out.mkdir(exist_ok=True)
    (out / f"{a.name}.json").write_text(json.dumps(result, indent=2) + "\n")
    np.save(out / f"{a.name}_oof.npy", oof)
    print(json.dumps({k: result[k] for k in ("name", "n_features", "oof_auc", "fold_auc_std", "seconds")}))


if __name__ == "__main__":
    main()
