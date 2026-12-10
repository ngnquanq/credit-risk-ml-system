"""Outer 5-fold CV on dev with record-level stacking features; sealed set untouched.

    python cv_stack.py <protocol_dir> <name> [--model lgb_wide] [--matrix matrix.pkl]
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


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("protocol_dir", type=Path)
    ap.add_argument("name")
    ap.add_argument("--model", default="lgb_wide", help="one or several, comma-separated; they share the stack features")
    ap.add_argument("--matrix", default="matrix.pkl")
    ap.add_argument("--sources", default="prev,bureau")
    ap.add_argument("--neighbors", action="store_true")
    ap.add_argument("--data", type=Path, default=Path.home() / "home-credit-credit-risk-model-stability/data")
    a = ap.parse_args()
    sys.path.insert(0, str(a.protocol_dir))
    import protocol as P
    from cv_experiment import fit_predict
    from record_stack import load_bureau, load_cards, load_installments, load_pos, load_previous, stack_aggregates

    d = pd.read_pickle(a.protocol_dir / a.matrix)
    X, y, dev = d["features"], d["target"], d["dev"]
    Xd, yd = X.loc[dev], y.loc[dev]
    loaders = {"prev": load_previous, "bureau": load_bureau, "pos": load_pos, "inst": load_installments,
               "card": load_cards}
    sources = {k: loaders[k](a.data) for k in a.sources.split(",")}
    print({k: v[0].shape for k, v in sources.items()}, flush=True)
    models = a.model.split(",")
    oofs = {m: np.zeros(len(dev)) for m in models}
    fold_aucs = {m: [] for m in models}
    t0 = time.time()
    for fold, (tr, va) in enumerate(P.folds(yd), 1):
        tr_ids, va_ids = Xd.index[tr].to_numpy(), Xd.index[va].to_numpy()
        aggs = pd.concat([stack_aggregates(rec, cols, order, name, yd, tr_ids, va_ids, seed=fold)
                          for name, (rec, cols, order) in sources.items()], axis=1)
        Xf = Xd.join(aggs)
        if a.neighbors:
            from neighbors import neighbor_features

            Xf = Xf.join(neighbor_features(Xd, yd, tr_ids, va_ids))
        fit, es = train_test_split(tr, test_size=0.1, random_state=P.SEED, stratify=yd.iloc[tr])
        for m in models:
            pred, _ = fit_predict(m, Xf.iloc[fit], yd.iloc[fit], Xf.iloc[es], yd.iloc[es], Xf.iloc[va], 0)
            oofs[m][va] = pred
            fold_aucs[m].append(float(roc_auc_score(yd.iloc[va], pred)))
        print(f"fold {fold} AUC { {m: round(fold_aucs[m][-1], 5) for m in models} } ({time.time() - t0:.0f}s)", flush=True)
    out = a.protocol_dir / "runs"
    for m in models:
        label = a.name if len(models) == 1 else f"{a.name}_{m}"
        res = {"name": label, "model": m, "stack_sources": list(sources), "n_features": Xf.shape[1],
               "oof_auc": float(roc_auc_score(yd, oofs[m])), "fold_auc": fold_aucs[m],
               "fold_auc_std": float(np.std(fold_aucs[m])), "seconds": round(time.time() - t0)}
        (out / f"{label}.json").write_text(json.dumps(res, indent=2) + "\n")
        np.save(out / f"{label}_oof.npy", oofs[m])
        print(json.dumps({k: res[k] for k in ("name", "n_features", "oof_auc", "fold_auc_std", "seconds")}), flush=True)


if __name__ == "__main__":
    main()
