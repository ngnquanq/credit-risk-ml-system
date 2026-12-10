import sys, json, numpy as np, pandas as pd
from pathlib import Path
from scipy.optimize import minimize
from scipy.stats import rankdata
from sklearn.metrics import roc_auc_score
proto = Path.home()/"home-credit-baseline.90F2S8/v2-protocol"
sys.path.insert(0, str(proto)); import protocol as P
d = pd.read_pickle(proto/"matrix.pkl"); y = d["target"].loc[d["dev"]].to_numpy()
names = sys.argv[1:]
O = np.column_stack([rankdata(np.load(proto/f"runs/{n}_oof.npy"))/len(y) for n in names])
auc = lambda p, idx=slice(None): roc_auc_score(y[idx], p[idx])
print("single:", {n: round(auc(O[:, i]), 5) for i, n in enumerate(names)})
print("mean blend:", round(auc(O.mean(1)), 5))
def fit_w(idx):
    f = lambda w: -auc(O @ (np.abs(w) / np.abs(w).sum()), idx)
    r = minimize(f, np.ones(O.shape[1]) / O.shape[1], method="Nelder-Mead", options={"xatol": 1e-3, "fatol": 1e-6})
    w = np.abs(r.x); return w / w.sum()
w = fit_w(slice(None)); print("weights (in-sample):", dict(zip(names, w.round(3))), "AUC", round(auc(O @ w), 5))
nested = np.zeros(len(y))
for tr, va in P.folds(pd.Series(y)):
    wf = fit_w(tr); nested[va] = O[va] @ wf
print("nested (weights fitted without the scored fold) AUC:", round(auc(nested), 5))
