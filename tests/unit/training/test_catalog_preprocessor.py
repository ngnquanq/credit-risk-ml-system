"""CatalogPreprocessor must reproduce the ColumnTransformer it replaced, bit for bit after float32."""

import numpy as np
import pandas as pd
import pytest
from sklearn.base import BaseEstimator, TransformerMixin, clone
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OrdinalEncoder

from training.feature_preprocessing import CatalogPreprocessor, build_preprocessor, load_feature_set


class _OldClipQuantiles(BaseEstimator, TransformerMixin):
    """The transformer that shipped before the shared library, copied verbatim."""

    def __init__(self, qlow=0.001, qhigh=0.999):
        self.qlow = qlow
        self.qhigh = qhigh

    def fit(self, X, y=None):
        frame = pd.DataFrame(X)
        self.lower_ = frame.quantile(self.qlow, interpolation="nearest")
        self.upper_ = frame.quantile(self.qhigh, interpolation="nearest")
        return self

    def transform(self, X):
        return pd.DataFrame(X).clip(self.lower_, self.upper_, axis=1).values


def _old_column_transformer(feature_set):
    def numeric(columns, imputer):
        return Pipeline([("clip", _OldClipQuantiles()), ("impute", imputer)]), columns

    parts = []
    for name, imputer in [
        ("num_other", SimpleImputer(strategy="median")),
        ("num_prev_ratio", SimpleImputer(strategy="median")),
        ("num_prev_other", SimpleImputer(strategy="constant", fill_value=0)),
    ]:
        columns = feature_set.group(name)
        if columns:
            parts.append((name, *numeric(columns, imputer)))
    parts.append((
        "cat",
        Pipeline([
            ("impute", SimpleImputer(strategy="most_frequent")),
            ("ord", OrdinalEncoder(handle_unknown="use_encoded_value", unknown_value=-1)),
        ]),
        feature_set.group("cat"),
    ))
    return ColumnTransformer(parts, remainder="drop")


def _data(feature_set, n, seed, *, unseen=False):
    rng = np.random.default_rng(seed)
    frame = pd.DataFrame(index=range(n))
    for column in feature_set.columns:
        if column in feature_set.group("cat"):
            levels = [f"{column[:3]}_{i}" for i in range(4)]
            values = rng.choice(levels, size=n, p=[0.5, 0.3, 0.15, 0.05]).astype(object)
            if unseen:
                values[rng.choice(n, 15, replace=False)] = "NEVER_SEEN"
        else:
            values = rng.standard_t(df=2, size=n) * 10 ** rng.integers(0, 6)
            values[rng.choice(n, 10, replace=False)] = 1e12
            values[rng.choice(n, 10, replace=False)] = -1e12
            if column.startswith("PREV_"):
                values = np.abs(values).round()
        frame[column] = values
        frame.loc[rng.choice(n, n // 10, replace=False), column] = np.nan
    return frame


@pytest.mark.parametrize("version", ["legacy-v1", "v2-no-gender"])
@pytest.mark.parametrize("seed", [0, 1, 2])
def test_matches_old_column_transformer(version, seed):
    feature_set = load_feature_set(version)
    train = _data(feature_set, 800, seed)
    old = _old_column_transformer(feature_set).fit(train)
    new = build_preprocessor(feature_set=feature_set).fit(train)

    # Training-like rows, then rows with unseen categories and missing values the fit never saw.
    for frame in (train, _data(feature_set, 400, seed + 100, unseen=True)):
        expected = old.transform(frame).astype(np.float32)
        actual = new.transform(frame)
        assert actual.dtype == np.float32
        assert np.array_equal(actual, expected)

    assert list(new.get_feature_names_out()) == [
        column for name in ("num_other", "num_prev_ratio", "num_prev_other", "cat")
        for column in feature_set.group(name)
    ]


def test_old_and_new_agree_when_a_category_is_always_missing_at_fit_time_for_some_rows():
    feature_set = load_feature_set("legacy-v1")
    train = _data(feature_set, 500, 7)
    cat = feature_set.group("cat")[0]
    train.loc[:, cat] = train[cat].where(train[cat] != train[cat].mode()[0])  # mode becomes missing
    old = _old_column_transformer(feature_set).fit(train)
    new = build_preprocessor(feature_set=feature_set).fit(train)
    assert np.array_equal(new.transform(train), old.transform(train).astype(np.float32))


def test_is_a_clonable_sklearn_step_inside_a_pipeline():
    feature_set = load_feature_set("legacy-v1")
    pre = build_preprocessor(feature_set=feature_set)
    assert isinstance(pre, CatalogPreprocessor)
    cloned = clone(pre)
    assert cloned.spec == pre.spec and not hasattr(cloned, "params_")
    frame = _data(feature_set, 200, 3)
    out = Pipeline([("pre", cloned)]).fit_transform(frame)
    assert out.shape == (200, len(feature_set.columns))
