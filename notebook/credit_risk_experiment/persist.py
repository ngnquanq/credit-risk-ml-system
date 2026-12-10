import sys, json, numpy as np, pandas as pd
from pathlib import Path
from scipy.stats import rankdata
proto = Path.home()/"home-credit-baseline.90F2S8/v2-protocol"
d = pd.read_pickle(proto/"matrix.pkl"); y = d["target"].loc[d["dev"]].to_numpy()
names = [n for n in sys.argv[1:] if (proto/f"runs/{n}_oof.npy").exists()]
R = np.column_stack([rankdata(np.load(proto/f"runs/{n}_oof.npy"))/len(y) for n in names])  # 1 = riskiest
print("models:", names)
print("rank correlation between models:\n", pd.DataFrame(R, columns=names).corr(method="spearman").round(3).to_string())
pos = y == 1
for thr in (0.40, 0.25):
    miss = R < thr                           # each model calls the person "safe" (bottom thr of all scores)
    k = miss[pos].sum(0)
    all_miss = miss[pos].all(1)
    # expected share if models failed independently on the defaulters they each miss
    indep = np.prod(miss[pos].mean(0))
    print(f"\nsafe zone = bottom {int(thr*100)}% of scores | defaulters: {pos.sum()}")
    print("  missed by each model:", dict(zip(names, (miss[pos].mean(0)*100).round(1))))
    print(f"  missed by ALL {len(names)} models: {all_miss.mean()*100:.1f}%  ({all_miss.sum()} people)   "
          f"| if models erred independently: {indep*100:.1f}%")
    anym = miss[pos].any(1)
    print(f"  missed by at least one: {anym.mean()*100:.1f}%  -> of those, missed by all: {all_miss.sum()/anym.sum()*100:.0f}%")
# how far wrong are they: average rank across models for defaulters vs the rest
avg = R.mean(1)
for lab, m in (("defaulters", pos), ("non-defaulters", ~pos)):
    q = np.quantile(avg[m], [.05, .25, .5, .75, .95]).round(2)
    print(f"mean-rank quantiles {lab} (5,25,50,75,95%): {q}")
# the 'always wrong' group: defaulters whose AVERAGE rank is in the bottom 25% of ALL people
hard = pos & (avg < 0.25)
print(f"\ndefaulters with average rank in the safest quarter: {hard.sum()} ({hard.sum()/pos.sum()*100:.1f}% of defaulters)")
# and false alarms on the other side
fa = (~pos) & (R > 0.90).all(1)
print(f"non-defaulters that ALL models put in the riskiest 10%: {fa.sum()} ({fa.sum()/(~pos).sum()*100:.2f}% of non-defaulters)")
