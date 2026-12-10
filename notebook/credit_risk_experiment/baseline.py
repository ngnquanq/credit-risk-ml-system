import hashlib
import json
import sys
from pathlib import Path

import pandas as pd
import sklearn
from sklearn.compose import ColumnTransformer, make_column_selector
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score
from sklearn.model_selection import train_test_split
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

def logistic_pipeline():
    preprocess = ColumnTransformer([
        ("number", make_pipeline(SimpleImputer(strategy="median"), StandardScaler()), make_column_selector(dtype_include="number")),
        ("category", make_pipeline(SimpleImputer(strategy="constant", fill_value="__missing__"), OneHotEncoder(handle_unknown="ignore")), make_column_selector(dtype_include="object")),
    ], sparse_threshold=1.0)
    estimator = LogisticRegression(C=1.0, max_iter=1000, solver="lbfgs")
    return make_pipeline(preprocess, estimator)


def main():
    source = Path(sys.argv[1])
    output = Path(sys.argv[2])
    output.mkdir(parents=True, exist_ok=True)
    with source.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    df = pd.read_csv(source)
    assert df.SK_ID_CURR.is_unique
    y = df.pop("TARGET")
    ids = df.pop("SK_ID_CURR")
    df = df.drop(columns="CODE_GENDER")
    train, holdout = train_test_split(df.index, test_size=0.2, random_state=42, stratify=y)
    pd.DataFrame({"SK_ID_CURR": ids.loc[holdout]}).to_csv(output / "holdout_ids.csv", index=False)
    model = logistic_pipeline()
    estimator = model[-1]
    model.fit(df.loc[train], y.loc[train])
    p = model.predict_proba(df.loc[holdout])[:, 1]
    report = dict(source_sha256=checksum, sklearn=sklearn.__version__, pandas=pd.__version__, seed=42,
                  features=df.shape[1], train_rows=len(train), holdout_rows=len(holdout),
                  iterations=int(estimator.n_iter_[0]), roc_auc=roc_auc_score(y.loc[holdout], p),
                  average_precision=average_precision_score(y.loc[holdout], p),
                  brier=brier_score_loss(y.loc[holdout], p))
    (output / "metrics.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
