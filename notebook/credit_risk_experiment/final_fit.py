"""Fit the best recipe (LightGBM, colsample 0.2) on every labelled row; write the submission CSV.

Three seeds are averaged. The number of trees comes from the CV runs (mean best iteration, scaled
up because the final fit sees about 56 percent more rows than a CV training split).

    python final_fit.py <protocol_dir>
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd

proto = Path(sys.argv[1])
d = pd.read_pickle(proto / "matrix_submit.pkl")
X, y, n_test = d["features"], d["target"], d["n_test"]
train_idx, test_idx = y.index, d["test_index"]
cv = json.load(open(proto / "runs/lgb_wide_all.json"))
trees = int(np.mean(cv["iterations"]) * 1.25)
print("labelled rows", len(train_idx), "| test rows", len(test_idx), "| trees", trees, flush=True)
pred = np.zeros(len(test_idx))
for seed in range(3):
    m = lgb.LGBMClassifier(objective="binary", n_estimators=trees, learning_rate=0.02, num_leaves=31,
                           min_child_samples=100, reg_lambda=10, reg_alpha=1, subsample=0.8, subsample_freq=1,
                           colsample_bytree=0.2, cat_smooth=100, max_bin=255, n_jobs=8, random_state=seed, verbosity=-1)
    m.fit(X.loc[train_idx], y)
    pred += m.predict_proba(X.loc[test_idx])[:, 1] / 3
    print("seed", seed, "done", flush=True)
sub = pd.DataFrame({"SK_ID_CURR": test_idx, "TARGET": pred})
assert len(sub) == 48744 and sub.SK_ID_CURR.is_unique and sub.TARGET.between(0, 1).all() and sub.TARGET.notna().all()
sample = pd.read_csv(Path.home() / "home-credit-credit-risk-model-stability/data/sample_submission.csv")
assert set(sample.SK_ID_CURR) == set(sub.SK_ID_CURR), "ids differ from sample_submission.csv"
sub = sub.set_index("SK_ID_CURR").loc[sample.SK_ID_CURR].reset_index()  # same order as the sample file
sub.to_csv(proto / "submission.csv", index=False)
print("written", proto / "submission.csv", "| mean predicted default rate", round(float(sub.TARGET.mean()), 4),
      "| train default rate", round(float(y.mean()), 4), flush=True)
