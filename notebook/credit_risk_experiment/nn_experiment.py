"""MLP on the same dev folds as the boosted trees, for a genuinely different ensemble member.

Preprocessing is fitted inside each training fold only: median imputation plus a missing-value
flag for every column that has gaps, RankGauss (quantile -> normal) for numbers, embeddings for
categories. Early stopping uses an inner split of the training fold. The sealed set is untouched.

    python nn_experiment.py <protocol_dir> <name> [--matrix matrix.pkl] [--seeds 2] [--events]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import QuantileTransformer

DEV = "cuda" if torch.cuda.is_available() else "cpu"


class Net(nn.Module):
    def __init__(self, n_num, cards, emb_dim=8, hidden=(512, 256, 128), drop=0.3):
        super().__init__()
        self.embs = nn.ModuleList(nn.Embedding(c + 1, min(emb_dim, (c + 1) // 2 + 1)) for c in cards)
        width = n_num + sum(e.embedding_dim for e in self.embs)
        layers = []
        for h in hidden:
            layers += [nn.Linear(width, h), nn.BatchNorm1d(h), nn.SiLU(), nn.Dropout(drop)]
            width = h
        self.body = nn.Sequential(*layers)
        self.head = nn.Linear(width, 1)

    def forward(self, x_num, x_cat):
        parts = [x_num] + [e(x_cat[:, i]) for i, e in enumerate(self.embs)]
        return self.head(self.body(torch.cat(parts, dim=1))).squeeze(1)


def prepare(X_tr, X_other, cats, nums):
    """Fit imputer, missing flags and RankGauss on the training rows; transform both."""
    med = X_tr[nums].median()
    gaps = [c for c in nums if X_tr[c].isna().any()]
    qt = QuantileTransformer(n_quantiles=1000, output_distribution="normal", subsample=200_000, random_state=0)

    def num(df):
        flags = df[gaps].isna().astype("float32").to_numpy()
        filled = df[nums].astype("float32").fillna(med.astype("float32"))
        return np.hstack([filled.to_numpy(), flags])

    qt.fit(num(X_tr)[:, : len(nums)])

    def to_num(df):
        m = num(df)
        m[:, : len(nums)] = qt.transform(m[:, : len(nums)])
        return np.nan_to_num(m).astype("float32")

    levels = {c: {v: i + 1 for i, v in enumerate(X_tr[c].astype(str).unique())} for c in cats}

    def to_cat(df):
        return np.column_stack([df[c].astype(str).map(levels[c]).fillna(0).astype(int).to_numpy() for c in cats]) \
            if cats else np.zeros((len(df), 0), dtype=int)

    return to_num(X_tr), to_cat(X_tr), [to_num(o) for o in X_other], [to_cat(o) for o in X_other], \
        [len(levels[c]) for c in cats]


def train_one(Xn, Xc, y, es_idx, tr_idx, cards, val, seed, epochs=40):
    torch.manual_seed(seed)
    net = Net(Xn.shape[1], cards).to(DEV)
    opt = torch.optim.AdamW(net.parameters(), lr=2e-3, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=3e-3, total_steps=epochs * ((len(tr_idx) + 1023) // 1024))
    t = lambda a, dt=torch.float32: torch.as_tensor(a, dtype=dt, device=DEV)  # noqa: E731
    xn, xc, yy = t(Xn), t(Xc, torch.long), t(y)
    best, best_state, stale = 0.0, None, 0
    for ep in range(epochs):
        net.train()
        perm = torch.as_tensor(np.random.default_rng(seed + ep).permutation(tr_idx), device=DEV)
        for i in range(0, len(perm), 1024):
            b = perm[i:i + 1024]
            if len(b) < 2:
                continue
            loss = nn.functional.binary_cross_entropy_with_logits(net(xn[b], xc[b]), yy[b])
            opt.zero_grad(); loss.backward(); opt.step(); sched.step()
        net.eval()
        with torch.no_grad():
            p = torch.sigmoid(net(xn[es_idx], xc[es_idx])).cpu().numpy()
        auc = roc_auc_score(y[es_idx], p)
        if auc > best:
            best, stale = auc, 0
            best_state = {k: v.clone() for k, v in net.state_dict().items()}
        else:
            stale += 1
            if stale >= 6:
                break
    net.load_state_dict(best_state)
    net.eval()
    with torch.no_grad():
        return [torch.sigmoid(net(t(vn), t(vc, torch.long))).cpu().numpy() for vn, vc in val], best


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("protocol_dir", type=Path)
    ap.add_argument("name")
    ap.add_argument("--matrix", default="matrix.pkl")
    ap.add_argument("--seeds", type=int, default=2)
    a = ap.parse_args()
    sys.path.insert(0, str(a.protocol_dir))
    import protocol as P

    d = pd.read_pickle(a.protocol_dir / a.matrix)
    X = d["features"].loc[d["dev"]]
    y = d["target"].loc[d["dev"]].to_numpy().astype("float32")
    cats = [c for c in X.columns if str(X[c].dtype) == "category"]
    nums = [c for c in X.columns if c not in cats]
    oof, fold_auc, t0 = np.zeros(len(X)), [], time.time()
    for fold, (tr, va) in enumerate(P.folds(pd.Series(y)), 1):
        Xn, Xc, (Vn,), (Vc,), cards = prepare(X.iloc[tr], [X.iloc[va]], cats, nums)
        pred = np.zeros(len(va))
        for seed in range(a.seeds):
            fit, es = train_test_split(np.arange(len(tr)), test_size=0.1, random_state=P.SEED + seed, stratify=y[tr])
            (p,), _ = train_one(Xn, Xc, y[tr], es, fit, cards, [(Vn, Vc)], seed)
            pred += p / a.seeds
        oof[va] = pred
        fold_auc.append(float(roc_auc_score(y[va], pred)))
        print(f"fold {fold} AUC {fold_auc[-1]:.5f} ({time.time() - t0:.0f}s)", flush=True)
    res = {"name": a.name, "model": "mlp", "matrix": a.matrix, "n_features": X.shape[1], "seeds": a.seeds,
           "features_hash": P.features_hash(X.columns), "oof_auc": float(roc_auc_score(y, oof)),
           "fold_auc": fold_auc, "fold_auc_std": float(np.std(fold_auc)), "seconds": round(time.time() - t0)}
    out = a.protocol_dir / "runs"
    (out / f"{a.name}.json").write_text(json.dumps(res, indent=2) + "\n")
    np.save(out / f"{a.name}_oof.npy", oof)
    print(json.dumps({k: res[k] for k in ("name", "n_features", "oof_auc", "fold_auc_std", "seconds")}))


if __name__ == "__main__":
    main()
