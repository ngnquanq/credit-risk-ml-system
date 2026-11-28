"""Build a tiny FIL (XGBoost UBJ) model repository layout for the Triton S3 probe. Usage: make_dummy_model.py OUTDIR"""
import pathlib, sys
import numpy as np, xgboost as xgb
out = pathlib.Path(sys.argv[1]); (out / "credit_risk" / "1").mkdir(parents=True, exist_ok=True)
rng = np.random.default_rng(0); X = rng.normal(size=(500, 5)).astype("float32"); y = (X[:, 0] + X[:, 1] > 0).astype(int)
b = xgb.train({"objective": "binary:logistic", "max_depth": 3, "tree_method": "hist"}, xgb.DMatrix(X, label=y), num_boost_round=10)
b.save_model(str(out / "credit_risk" / "1" / "xgboost.ubj"))
(out / "credit_risk" / "config.pbtxt").write_text('''name: "credit_risk"
backend: "fil"
max_batch_size: 1024
default_model_filename: "xgboost.ubj"
input [{ name: "input__0" data_type: TYPE_FP32 dims: [ 5 ] }]
output [{ name: "output__0" data_type: TYPE_FP32 dims: [ 2 ] }]
instance_group [{ count: 1 kind: KIND_CPU }]
parameters [{ key: "model_type" value: { string_value: "xgboost_ubj" } },
            { key: "output_class" value: { string_value: "true" } },
            { key: "predict_proba" value: { string_value: "true" } },
            { key: "threshold" value: { string_value: "0.5" } }]
''')
