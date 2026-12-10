"""Where does the best model fail, and do the failures share anything? Dev out-of-fold only.

Reads runs/<name>_oof.npy (out-of-fold scores) and matrix.pkl. The sealed set is never touched.

    python error_analysis.py <protocol_dir> <run_name>
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import rankdata
from sklearn.metrics import roc_auc_score

proto, run = Path(sys.argv[1]), sys.argv[2]
sys.path.insert(0, str(proto))
import protocol as P  # noqa: E402

d = pd.read_pickle(proto / "matrix.pkl")
X, y = d["features"].loc[d["dev"]], d["target"].loc[d["dev"]]
score = pd.Series(np.load(proto / "runs" / f"{run}_oof.npy"), index=X.index)
pct = pd.Series(rankdata(score) / len(score), index=X.index)  # 1 = riskiest
out: dict = {"run": run, "rows": len(y), "default_rate": float(y.mean()), "auc": float(roc_auc_score(y, score))}

# 1. Segments: size, default rate, AUC inside the segment, calibration (observed / predicted).
flags = pd.DataFrame(index=X.index)
flags["has_bureau"] = X.bureau_count.fillna(0).gt(0)
flags["has_previous_loans"] = X.prev_count.fillna(0).gt(0)
flags["has_installments"] = X.payment_observed_count.fillna(0).gt(0)
flags["has_pos"] = X.pos_accounts.fillna(0).gt(0)
flags["has_card"] = X.card_accounts.fillna(0).gt(0)
flags["ext_scores_observed"] = X.external_observed.fillna(0).astype(int).astype(str)
flags["employment"] = np.where(X.DAYS_EMPLOYED.eq(365243), "no_employment_sentinel", "employed")
flags["age_band"] = pd.cut(X.new_age_years, [0, 25, 30, 40, 50, 60, 100]).astype(str)
flags["credit_to_income"] = pd.qcut(X.AMT_CREDIT / X.AMT_INCOME_TOTAL, 5, duplicates="drop").astype(str)
flags["contract"] = X.NAME_CONTRACT_TYPE.astype(str)
flags["income_type"] = X.NAME_INCOME_TYPE.astype(str)
flags["education"] = X.NAME_EDUCATION_TYPE.astype(str)
rows = []
for col in flags:
    for level, idx in flags.groupby(col).groups.items():
        yy = y.loc[idx]
        if len(yy) < 1500 or yy.nunique() < 2:
            continue
        rows.append({"segment": col, "level": str(level), "n": len(yy), "default_rate": round(float(yy.mean()), 4),
                     "auc": round(float(roc_auc_score(yy, score.loc[idx])), 4),
                     "observed_over_predicted": round(float(yy.mean() / score.loc[idx].mean()), 3)})
seg = pd.DataFrame(rows)
out["segments_weakest_auc"] = seg.sort_values("auc").head(12).to_dict("records")
out["segments_strongest_auc"] = seg.sort_values("auc").tail(5).to_dict("records")

# 2. Where the ranking loses: missed defaulters (positives in the safest 40%) vs caught ones (riskiest 20%).
positives = y.eq(1)
missed, caught = positives & pct.lt(0.40), positives & pct.gt(0.80)
out["missed_defaulters"] = {"n": int(missed.sum()), "share_of_defaulters": float(missed.sum() / positives.sum()),
                            "caught_n": int(caught.sum())}
numeric = X.select_dtypes("number").columns
safe_band = pct.lt(0.40)
neg_safe = y.eq(0) & safe_band
smd = {}
for c in numeric:
    a, b = X.loc[missed, c].astype(float), X.loc[neg_safe, c].astype(float)
    if a.notna().sum() > 200 and b.notna().sum() > 200:
        pooled = np.sqrt((a.var() + b.var()) / 2)
        smd[c] = float((a.mean() - b.mean()) / pooled) if pooled > 0 else 0.0
out["missed_vs_safe_nondefaulters_numeric_smd"] = dict(sorted(smd.items(), key=lambda kv: -abs(kv[1]))[:15])
out["missed_vs_caught_numeric_smd"] = {}
sm2 = {}
for c in numeric:
    a, b = X.loc[missed, c].astype(float), X.loc[caught, c].astype(float)
    if a.notna().sum() > 200 and b.notna().sum() > 200:
        pooled = np.sqrt((a.var() + b.var()) / 2)
        sm2[c] = float((a.mean() - b.mean()) / pooled) if pooled > 0 else 0.0
out["missed_vs_caught_numeric_smd"] = dict(sorted(sm2.items(), key=lambda kv: -abs(kv[1]))[:15])
cat_lift = []
for c in ["OCCUPATION_TYPE", "ORGANIZATION_TYPE", "NAME_INCOME_TYPE", "NAME_EDUCATION_TYPE", "NAME_FAMILY_STATUS",
          "NAME_HOUSING_TYPE", "NAME_CONTRACT_TYPE", "WEEKDAY_APPR_PROCESS_START", "FLAG_OWN_CAR"]:
    s = X[c].astype(str)
    rate_missed = s.loc[missed].value_counts(normalize=True)
    rate_safe = s.loc[neg_safe].value_counts(normalize=True)
    for level in rate_missed.index:
        if rate_missed[level] > 0.02 and level in rate_safe.index:
            cat_lift.append({"column": c, "level": level, "share_in_missed": round(float(rate_missed[level]), 3),
                             "share_in_safe_nondefaulters": round(float(rate_safe[level]), 3),
                             "lift": round(float(rate_missed[level] / rate_safe[level]), 2)})
out["categorical_lift_missed_vs_safe"] = sorted(cat_lift, key=lambda r: -abs(np.log(r["lift"])))[:12]

# 3. Is there signal left in the "safe" 40%? A fresh model on that band only (CV, no leakage).
import lightgbm as lgb  # noqa: E402
from sklearn.model_selection import StratifiedKFold  # noqa: E402

band = safe_band
Xb, yb = X.loc[band], y.loc[band]
oof_b = np.zeros(len(yb))
for tr, va in StratifiedKFold(5, shuffle=True, random_state=P.SEED).split(Xb, yb):
    m = lgb.LGBMClassifier(n_estimators=400, learning_rate=0.03, num_leaves=15, min_child_samples=200,
                           colsample_bytree=0.3, subsample=0.8, subsample_freq=1, reg_lambda=10, n_jobs=8, verbosity=-1)
    m.fit(Xb.iloc[tr], yb.iloc[tr])
    oof_b[va] = m.predict_proba(Xb.iloc[va])[:, 1]
out["safe_band"] = {"rows": int(len(yb)), "defaults": int(yb.sum()), "default_rate": float(yb.mean()),
                    "main_model_auc_inside_band": float(roc_auc_score(yb, score.loc[band])),
                    "specialist_auc_inside_band": float(roc_auc_score(yb, oof_b)),
                    "note": "specialist trained and scored by 5-fold CV on the band only"}
# 4. Loss concentration: how much of the AUC deficit sits where.
for label, mask in {"low_score_positives_bottom20": positives & pct.lt(0.20),
                    "high_score_negatives_top10": y.eq(0) & pct.gt(0.90)}.items():
    out[label] = {"n": int(mask.sum()), "share_of_class": float(mask.sum() / (positives.sum() if "positives" in label else y.eq(0).sum()))}
(proto / "runs" / f"{run}_error_analysis.json").write_text(json.dumps(out, indent=2, default=float) + "\n")
print(json.dumps(out, indent=1, default=float)[:9000])
