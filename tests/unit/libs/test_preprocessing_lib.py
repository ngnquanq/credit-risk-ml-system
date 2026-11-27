import ast
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import preprocessing
from preprocessing import fit, params_digest, transform

SPEC = {
    "num_other": ["A", "B"],
    "num_prev_ratio": ["R"],
    "num_prev_other": ["C"],
    "cat": ["K", "L"],
}


def _frame(n=300, seed=0):
    rng = np.random.default_rng(seed)
    frame = pd.DataFrame({
        "A": rng.normal(size=n),
        "B": rng.exponential(size=n),
        "R": rng.uniform(size=n),
        "C": rng.integers(0, 50, size=n).astype(float),
        "K": rng.choice(["x", "y", "z"], size=n, p=[0.5, 0.3, 0.2]),
        "L": rng.choice(["p", "q"], size=n),
    })
    for column in ["A", "R", "C", "K"]:
        frame.loc[rng.choice(n, 20, replace=False), column] = np.nan
    return frame


def test_fit_is_deterministic_and_json_round_trips():
    frame = _frame()
    params = fit(frame, SPEC)
    assert params == fit(frame.copy(), SPEC)
    restored = json.loads(json.dumps(params, allow_nan=False))
    assert restored == params
    assert np.array_equal(transform(restored, frame), transform(params, frame))


def test_output_order_is_group_order_not_input_order():
    params = fit(_frame(), {"cat": ["K"], "num_prev_other": ["C"], "num_other": ["B", "A"]})
    assert params["feature_order"] == ["B", "A", "C", "K"]
    assert transform(params, _frame()).shape == (300, 4)


def test_transform_is_float32_and_ignores_extra_columns():
    frame = _frame()
    params = fit(frame, SPEC)
    out = transform(params, frame.assign(EXTRA=1, SK_ID_CURR=range(len(frame))))
    assert out.dtype == np.float32
    assert np.array_equal(out, transform(params, frame))


def test_digest_is_stable_and_sensitive():
    params = fit(_frame(), SPEC)
    assert params_digest(params) == params_digest(json.loads(json.dumps(params)))
    changed = json.loads(json.dumps(params))
    changed["numeric"]["A"]["impute"] += 1e-9
    assert params_digest(changed) != params_digest(params)


def test_categories_unknown_and_missing():
    train = pd.DataFrame({"K": ["b", "a", "b", "c", None]})
    params = fit(train, {"cat": ["K"]})
    assert params["categorical"]["K"]["codes"] == {"a": 0, "b": 1, "c": 2}
    assert params["categorical"]["K"]["fill"] == "b"
    out = transform(params, pd.DataFrame({"K": ["a", "c", "never-seen", None, np.nan]}))
    assert out[:, 0].tolist() == [0, 2, -1, 1, 1]


def test_most_frequent_tie_takes_smallest_category():
    params = fit(pd.DataFrame({"K": ["b", "a", "b", "a", "c"]}), {"cat": ["K"]})
    assert params["categorical"]["K"]["fill"] == "a"


def test_clip_then_median_and_zero_fill():
    values = list(range(1, 1001)) + [10**9]
    frame = pd.DataFrame({"A": values + [np.nan], "C": values + [np.nan]})
    params = fit(frame, {"num_other": ["A"], "num_prev_other": ["C"]})
    assert params["numeric"]["A"]["clip_high"] < 10**9
    assert params["numeric"]["C"]["impute"] == 0.0
    out = transform(params, pd.DataFrame({"A": [np.nan, -5.0, 10.0**12], "C": [np.nan, 1.0, 2.0]}))
    assert out[0, 0] == np.float32(params["numeric"]["A"]["impute"])
    assert out[1, 0] == np.float32(params["numeric"]["A"]["clip_low"])
    assert out[2, 0] == np.float32(params["numeric"]["A"]["clip_high"])
    assert out[0, 1] == 0.0


def test_all_missing_columns_are_kept_and_filled():
    frame = pd.DataFrame({"A": [np.nan, np.nan], "K": [None, None]})
    params = fit(frame, {"num_other": ["A"], "cat": ["K"]})
    assert transform(params, frame).tolist() == [[0.0, -1.0], [0.0, -1.0]]
    json.dumps(params, allow_nan=False)


def test_numeric_category_values_collapse():
    params = fit(pd.DataFrame({"K": [2, 10, 2]}), {"cat": ["K"]})
    assert params["categorical"]["K"]["codes"] == {"2.0": 0, "10.0": 1}
    assert transform(params, pd.DataFrame({"K": [10.0, 2]}))[:, 0].tolist() == [1, 0]


def test_missing_input_column_and_bad_schema_are_rejected():
    params = fit(_frame(), SPEC)
    with pytest.raises(ValueError, match="Missing columns"):
        transform(params, _frame().drop(columns="A"))
    with pytest.raises(ValueError, match="schema_version"):
        transform({**params, "schema_version": 99}, _frame())
    with pytest.raises(ValueError, match="more than once"):
        fit(_frame(), {"num_other": ["A"], "num_prev_other": ["A"]})


def test_library_does_not_import_scikit_learn():
    root = Path(preprocessing.__file__).parent
    imported = set()
    for path in root.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                imported.add(node.module.split(".")[0])
    assert not {"sklearn", "scipy", "xgboost", "mlflow"} & imported
    assert imported - {"preprocessing"} <= {"__future__", "collections", "hashlib", "json", "math", "typing", "numpy", "pandas"}
