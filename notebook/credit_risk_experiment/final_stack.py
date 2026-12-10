"""Fit the stacked recipe once and either score the sealed set (a logged milestone) or write a submission.

    python final_stack.py <protocol_dir> sealed <milestone> [--seeds 3]
    python final_stack.py <protocol_dir> submit            # fits on every labelled row, writes submission_stack.csv

Same procedure as the CV that chose the recipe: record-level scores are out of fold for the
training applicants and come from a model fitted on them for the applicants being scored;
the booster stops early on a 10 percent split of the training rows.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.model_selection import train_test_split


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("protocol_dir", type=Path)
    ap.add_argument("mode", choices=["sealed", "submit"])
    ap.add_argument("milestone", nargs="?")
    ap.add_argument("--seeds", type=int, default=3)
    ap.add_argument("--sources", default="prev,bureau,pos,inst,card")
    ap.add_argument("--cv-run", default="lgb_wide_stack5")
    ap.add_argument("--data", type=Path, default=Path.home() / "home-credit-credit-risk-model-stability/data")
    a = ap.parse_args()
    sys.path.insert(0, str(a.protocol_dir))
    import protocol as P
    from cv_experiment import fit_predict
    from record_stack import load_bureau, load_cards, load_installments, load_pos, load_previous, stack_aggregates

    loaders = {"prev": load_previous, "bureau": load_bureau, "pos": load_pos, "inst": load_installments, "card": load_cards}
    sources = {k: loaders[k](a.data) for k in a.sources.split(",")}
    if a.mode == "sealed":
        d = pd.read_pickle(a.protocol_dir / "matrix.pkl")
        X, y = d["features"], d["target"]
        train_ids, apply_ids = d["dev"].to_numpy(), d["sealed"].to_numpy()
        target = y.loc[d["dev"]]  # sealed labels are not passed to anything that fits
    else:
        d = pd.read_pickle(a.protocol_dir / "matrix_submit.pkl")
        X, y = d["features"], d["target"]
        train_ids, apply_ids = y.index.to_numpy(), d["test_index"].to_numpy()
        target = y
    assert not set(train_ids) & set(apply_ids)
    aggs = pd.concat([stack_aggregates(rec, cols, order, name, target, train_ids, apply_ids, seed=0)
                      for name, (rec, cols, order) in sources.items()], axis=1)
    Xf = X.join(aggs)
    Xtr, Xap = Xf.loc[train_ids], Xf.loc[apply_ids]
    ytr = target.loc[train_ids]
    pred = np.zeros(len(Xap))
    for seed in range(a.seeds):
        fit, es = train_test_split(np.arange(len(Xtr)), test_size=0.1, random_state=P.SEED + seed, stratify=ytr)
        p, it = fit_predict("lgb_wide", Xtr.iloc[fit], ytr.iloc[fit], Xtr.iloc[es], ytr.iloc[es], Xap, seed)
        pred += p / a.seeds
        print("seed", seed, "trees", it, flush=True)
    if a.mode == "sealed":
        cv = json.load(open(a.protocol_dir / "runs" / f"{a.cv_run}.json"))
        auc = P.score_sealed(a.milestone, y.loc[d["sealed"]], pred, cv_auc=cv["oof_auc"],
                             features_hash=P.features_hash(Xf.columns),
                             note=f"LightGBM colsample 0.2 + record stacking ({a.sources}), fit on dev, {a.seeds} seeds")
        print("SEALED AUC", round(auc, 5), "| CV", round(cv["oof_auc"], 5), "| gap", round(cv["oof_auc"] - auc, 5))
    else:
        sub = pd.DataFrame({"SK_ID_CURR": apply_ids, "TARGET": pred})
        sample = pd.read_csv(a.data / "sample_submission.csv")
        assert len(sub) == 48744 and sub.TARGET.between(0, 1).all() and set(sample.SK_ID_CURR) == set(sub.SK_ID_CURR)
        sub.set_index("SK_ID_CURR").loc[sample.SK_ID_CURR].reset_index().to_csv(
            a.protocol_dir / "submission_stack.csv", index=False)
        print("written submission_stack.csv | mean predicted", round(float(pred.mean()), 4))


if __name__ == "__main__":
    main()
