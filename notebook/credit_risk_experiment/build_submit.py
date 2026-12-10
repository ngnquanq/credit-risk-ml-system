"""Features for the competition's test applications, then a final model and a submission file.

Same recipe as build_matrix.py (label-free features; peer medians fitted on dev rows only),
extended to application_test.csv. The final model is fitted on every labelled row.

    python build_submit.py <data_dir> <codex_dir> <protocol_dir>
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd


def main(data_dir: str, codex_dir: str, protocol_dir: str) -> None:
    data, codex, proto = Path(data_dir), Path(codex_dir), Path(protocol_dir)
    sys.path[:0] = [str(codex), str(proto)]
    import build_matrix as B
    import protocol as P
    from behavior_features import add_peer_ratios, installment_windows
    from history_features import history_features
    from history_windows import history_windows

    ref = pd.read_pickle(proto / "matrix.pkl")  # for the dev ids, the column order and a consistency check
    train = pd.read_csv(data / "application_train.csv").set_index("SK_ID_CURR", verify_integrity=True)
    test = pd.read_csv(data / "application_test.csv").set_index("SK_ID_CURR", verify_integrity=True)
    assert not set(train.index) & set(test.index)
    target = train.pop("TARGET")
    features = pd.concat([train, test]).drop(columns="CODE_GENDER")
    n_test = len(test)

    features["annuity_to_income"] = B._div(features.AMT_ANNUITY, features.AMT_INCOME_TOTAL)
    features["credit_to_goods"] = B._div(features.AMT_CREDIT, features.AMT_GOODS_PRICE)
    features = features.join(history_features(data), validate="one_to_one")
    features = features.join(history_windows(data), validate="one_to_one")
    ext = features[["EXT_SOURCE_1", "EXT_SOURCE_2", "EXT_SOURCE_3"]]
    features["external_mean"], features["external_min"] = ext.mean(axis=1), ext.min(axis=1)
    features["external_std"], features["external_observed"] = ext.std(axis=1), ext.count(axis=1)
    features["employment_to_age"] = features.DAYS_EMPLOYED.where(features.DAYS_EMPLOYED.lt(0)).div(features.DAYS_BIRTH)
    features["credit_to_annuity"] = B._div(features.AMT_CREDIT, features.AMT_ANNUITY)
    features = features.join(installment_windows(data), validate="one_to_one")
    add_peer_ratios(features, ref["dev"])  # same label-free medians as for the CV matrix
    new = pd.concat([B.application_extras(features), B.previous_application_rate(data), B.decayed_repayment(data)], axis=1)
    features = features.join(new, how="left", validate="one_to_one")
    for name in features.select_dtypes(include="object"):
        features[name] = features[name].astype("category")

    assert list(features.columns) == list(ref["features"].columns), "column mismatch with the CV matrix"
    same = ref["features"].index.intersection(features.index)
    a = ref["features"].loc[same].select_dtypes("number").iloc[:2000]
    b = features.loc[a.index, a.columns]
    drift = float(np.nanmax(np.abs(a.to_numpy(dtype=float) - b.to_numpy(dtype=float))))
    print("max |CV matrix - submit matrix| on 2000 shared rows:", drift, flush=True)
    assert drift < 1e-6, "features for training rows changed"
    out = {"features": features, "target": target, "n_test": n_test, "test_index": test.index,
           "features_hash": P.features_hash(features.columns)}
    pd.to_pickle(out, proto / "matrix_submit.pkl")
    print("saved", features.shape, "test rows", n_test, flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:4])
