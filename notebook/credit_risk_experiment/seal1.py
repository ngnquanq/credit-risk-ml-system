import sys, json, numpy as np, pandas as pd
from pathlib import Path
import lightgbm as lgb
proto = Path.home()/"home-credit-baseline.90F2S8/v2-protocol"
sys.path.insert(0, str(proto)); import protocol as P
d = pd.read_pickle(proto/"matrix.pkl"); X, y = d["features"], d["target"]
run = json.load(open(proto/"runs/lgb_wide_all.json"))
n = int(np.mean(run["iterations"]) * 1.1)  # trained on 25% more rows than a CV training split
print("iterations from CV:", run["iterations"], "->", n)
m = lgb.LGBMClassifier(objective="binary", n_estimators=n, learning_rate=0.02, num_leaves=31, min_child_samples=100,
                       reg_lambda=10, reg_alpha=1, subsample=0.8, subsample_freq=1, colsample_bytree=0.2, cat_smooth=100,
                       max_bin=255, n_jobs=8, random_state=0, verbosity=-1)
m.fit(X.loc[d["dev"]], y.loc[d["dev"]])
p = m.predict_proba(X.loc[d["sealed"]])[:, 1]
auc = P.score_sealed("m1-lgb-wide-293", y.loc[d["sealed"]], p, cv_auc=run["oof_auc"], features_hash=run["features_hash"],
                     note="LightGBM colsample 0.2, fit on all dev, trees from CV mean x1.1")
print("SEALED AUC", round(auc, 5), "| CV AUC", round(run["oof_auc"], 5), "| gap", round(run["oof_auc"] - auc, 5))
