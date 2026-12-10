"""Mean target of the k nearest applicants in a small, well-chosen feature space (GPU brute force).

A top solution reported using the mean target of the 500 nearest neighbours in the space of the
external scores and the credit-to-annuity ratio. Leak control:
- the neighbours always come from the *training* rows only;
- for a training row its own label is excluded (the row is dropped from its own neighbour list);
- the validation, sealed and test labels are never read.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import torch

SPACES = {
    "a": ["EXT_SOURCE_1", "EXT_SOURCE_2", "EXT_SOURCE_3", "credit_to_annuity"],
    "b": ["EXT_SOURCE_2", "EXT_SOURCE_3", "new_age_years", "annuity_to_income"],
}


def _matrix(frame: pd.DataFrame, cols: list[str], stats: tuple[pd.Series, pd.Series, pd.Series]):
    med, mean, std = stats
    block = frame[cols].astype("float64")
    flags = block.isna().astype("float64")[[c for c in cols if c.startswith("EXT_SOURCE_1")]]
    filled = block.fillna(med)
    z = ((filled - mean) / std).to_numpy(dtype="float32")
    return np.hstack([z, flags.to_numpy(dtype="float32")])


def neighbor_features(X: pd.DataFrame, y: pd.Series, train_ids, apply_ids, ks=(100, 500), chunk=2048) -> pd.DataFrame:
    """Neighbour target means for train rows (self excluded) and apply rows, as a frame indexed by id."""
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    train_ids, apply_ids = np.asarray(train_ids), np.asarray(apply_ids)
    Xt, Xa = X.loc[train_ids], X.loc[apply_ids]
    yt = torch.as_tensor(y.loc[train_ids].to_numpy(dtype="float32"), device=dev)
    kmax = max(ks)
    out = pd.DataFrame(index=np.concatenate([train_ids, apply_ids]))
    for name, cols in SPACES.items():
        block = Xt[cols].astype("float64")
        stats = (block.median(), block.fillna(block.median()).mean(), block.fillna(block.median()).std().replace(0, 1))
        T = torch.as_tensor(_matrix(Xt, cols, stats), device=dev)
        for label, queries, is_train in (("train", _matrix(Xt, cols, stats), True), ("apply", _matrix(Xa, cols, stats), False)):
            Q = torch.as_tensor(queries, device=dev)
            res = {k: [] for k in ks}
            dist_mean = []
            for start in range(0, len(Q), chunk):
                d = torch.cdist(Q[start:start + chunk], T)
                if is_train:  # remove the row itself: its own distance is 0 at its own position
                    idx = torch.arange(start, min(start + chunk, len(Q)), device=dev)
                    d[torch.arange(len(idx), device=dev), idx] = float("inf")
                vals, nn_idx = torch.topk(d, kmax, dim=1, largest=False)
                labels = yt[nn_idx]
                for k in ks:
                    res[k].append(labels[:, :k].mean(dim=1).cpu().numpy())
                dist_mean.append(vals[:, :ks[0]].mean(dim=1).cpu().numpy())
            for k in ks:
                out.loc[train_ids if is_train else apply_ids, f"nb_{name}_{k}"] = np.concatenate(res[k])
            out.loc[train_ids if is_train else apply_ids, f"nb_{name}_dist"] = np.concatenate(dist_mean)
    return out
