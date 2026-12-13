"""Exercise both registration entry points with locally serialized MLflow models."""

import ast
from contextlib import contextmanager
import json
from pathlib import Path
import shutil
import sys
from functools import partial
from types import ModuleType, SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from test_promoter import World
from training import train_register
from training.feature_preprocessing import load_feature_set
from training.pipeline_splits import row_identity, tuning_split

ROOT = Path(__file__).resolve().parents[4]
LIFECYCLE = ROOT / "services/model-lifecycle"
PIPELINE = LIFECYCLE / "pipeline/pipeline.py"


@pytest.fixture
def registration(tmp_path, monkeypatch):
    import mlflow
    import mlflow.sklearn

    feature_set = load_feature_set("legacy-v1")
    rng = np.random.default_rng(42)
    n = 160
    categorical = set(feature_set.group("cat"))
    frame = pd.DataFrame({
        col: rng.choice(["test_a", "test_b", "test_c"], n) if col in categorical else rng.normal(size=n)
        for col in feature_set.columns
    })
    frame["TARGET"] = np.arange(n) % 2
    frame["SK_ID_CURR"] = np.arange(n) + 1000
    csv = tmp_path / "snapshot.csv"
    frame.to_csv(csv, index=False)

    root = tmp_path / "mlflow-local"
    root.mkdir()
    run = SimpleNamespace(info=SimpleNamespace(run_id="test-run", artifact_uri=root.as_uri()))
    tags = {}
    aliases = {"champion": "1"}
    version = SimpleNamespace(run_id=run.info.run_id, version="2")

    @contextmanager
    def start_run():
        yield run

    def log_model(*, registered_model_name, artifact_path, **kwargs):
        if "code_paths" in kwargs:
            # The KFP trainer pins MLflow 2.14, whose sklearn flavor defaults to cloudpickle.
            kwargs["serialization_format"] = "cloudpickle"
        mlflow.sklearn.save_model(path=root / artifact_path, pip_requirements=[], **kwargs)
        return SimpleNamespace(model_uri=(root / artifact_path).as_uri())

    def log_artifact(filename, artifact_path=None):
        dest = root / (artifact_path or "")
        dest.mkdir(exist_ok=True, parents=True)
        shutil.copy(filename, dest)

    def log_dict(obj, filename):
        dest = root / filename
        dest.parent.mkdir(exist_ok=True, parents=True)
        dest.write_text(json.dumps(obj))

    client = SimpleNamespace(
        search_model_versions=lambda _: [version],
        set_model_version_tag=lambda name, version, key, value: tags.update({key: value}),
        set_registered_model_alias=lambda name, role, version: aliases.update({role: str(version)}),
    )

    monkeypatch.setattr(mlflow.sklearn, "log_model", log_model)
    monkeypatch.setattr(mlflow, "start_run", start_run)
    monkeypatch.setattr(mlflow, "get_tracking_uri", lambda: root.as_uri())
    monkeypatch.setattr(mlflow, "log_artifact", log_artifact)
    monkeypatch.setattr(mlflow, "log_artifacts", lambda src, artifact_path: shutil.copytree(src, root / artifact_path))
    monkeypatch.setattr(mlflow, "log_dict", log_dict)
    monkeypatch.setattr(mlflow, "log_text", lambda *a, **k: None)
    for name in ("set_experiment", "set_tags", "log_metric", "log_metrics", "log_params"):
        monkeypatch.setattr(mlflow, name, lambda *a, **k: None)
    monkeypatch.setattr(mlflow.tracking, "MlflowClient", lambda: client)
    return SimpleNamespace(root=root, csv=csv, frame=frame, features=feature_set, aliases=aliases, tags=tags)


def assert_signature_only(registration):
    from mlflow.models import Model

    model_dir = registration.root / "model"
    metadata = Model.load(str(model_dir / "MLmodel"))
    assert metadata.signature.inputs.input_names() == list(registration.features.columns)
    assert metadata.saved_input_example_info is None
    assert not list(model_dir.rglob("*input_example*"))


def test_local_registration_with_calibration_refuses_alias_and_triton_recovers(registration, tmp_path, monkeypatch, capsys):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({
        "model_type": "xgboost", "hyperparameters": {"n_estimators": 3, "max_depth": 2},
        "calibration_method": "isotonic",
    }))
    monkeypatch.setattr(sys, "argv", ["train_register", "--data", str(registration.csv), "--config", str(config),
                                    "--alias", "champion"])
    assert train_register.main() == 1
    assert registration.aliases["champion"] == "1"
    assert "Evaluation-only registration" in capsys.readouterr().out
    assert_signature_only(registration)
    serving = registration.root / "serving"
    assert [file.name for file in serving.iterdir()] == ["feast_metadata.yaml"]

    world = World(tmp_path / "restart")
    world.source.add("1")
    world.source.champion = registration.aliases["champion"]
    assert world.run() == "promoted"
    route = world.routing.read()

    # Reproduce a pending alias left by an older registry client, using the real CLI output.
    world.source.bundles["2"] = serving
    world.source.champion = "2"
    assert world.run() == "rejected"
    world.new_reconciler()
    world.triton.loaded.clear()
    assert world.reconciler.publish_only() == "routed:1"
    world.triton.load()
    assert world.triton.version_ready("1")
    assert not world.triton.version_ready("2")
    assert world.routing.read() == route


def run_component(name, **kwargs):
    # The component body is the code KFP ships to the worker. Execute it without a KFP SDK or cluster.
    tree = ast.parse(PIPELINE.read_text())
    body = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
    body.decorator_list = []
    source = ast.Module(body=[ast.parse("from __future__ import annotations").body[0], body], type_ignores=[])
    scope = {}
    exec(compile(source, str(PIPELINE), "exec"), scope)
    return scope[name](**kwargs)


def run_ray_trial(monkeypatch, holdout, **kwargs):
    ray = ModuleType("ray")
    ray.init = lambda **_: None
    tune = ModuleType("ray.tune")
    ray.tune = tune
    reported = []

    def with_parameters(trainable, *, train, validation):
        tuning_ids = train[0].index.union(validation[0].index)
        assert tuning_ids.intersection(holdout.index).empty
        assert train[0].index.intersection(validation[0].index).empty
        return partial(trainable, train=train, validation=validation)

    class Tuner:
        def __init__(self, trainable, **unused):
            self.trainable = trainable

        def fit(self):
            config = {"n_estimators": 3, "max_depth": 2}
            self.trainable(config)
            return SimpleNamespace(get_best_result=lambda **_: SimpleNamespace(config=config))

    tune.with_parameters = with_parameters
    tune.with_resources = lambda trainable, _: trainable
    tune.Tuner = Tuner
    tune.TuneConfig = lambda **_: None
    tune.randint = tune.uniform = tune.loguniform = lambda *bounds: bounds
    monkeypatch.setitem(sys.modules, "ray", ray)
    monkeypatch.setitem(sys.modules, "ray.tune", tune)
    monkeypatch.setitem(sys.modules, "ray.tune.schedulers", SimpleNamespace(ASHAScheduler=lambda **_: None))
    monkeypatch.setitem(sys.modules, "ray.air", SimpleNamespace(session=SimpleNamespace(report=reported.append)))
    best_params = run_component("ray_tune_hyperparams", **kwargs)
    assert len(reported) == 1 and 0 <= reported[0]["auc"] <= 1
    return best_params


def test_kfp_registration_logs_signature_and_independent_split_lineage(registration, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(LIFECYCLE / "training"))
    for key in ("MLFLOW_TRACKING_URI", "MLFLOW_S3_ENDPOINT_URL", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(key, "offline-test")
    development, holdout = [SimpleNamespace(path=str(tmp_path / name)) for name in ("development", "holdout")]
    config = json.dumps({"base_params": {"n_estimators": 3, "max_depth": 2, "n_jobs": 1}})
    sha = run_component(
        "split_training_snapshot", data=SimpleNamespace(path=str(registration.csv)), config_json=config,
        entity_key="sk_id_curr", development=development, holdout=holdout,
    )
    dev_frame, outer = (pd.read_parquet(artifact.path) for artifact in (development, holdout))
    tune_train, tune_validation = tuning_split(dev_frame)
    tuning = {"train": row_identity(tune_train), "validation": row_identity(tune_validation)}
    params = run_ray_trial(monkeypatch, outer, data=development, config_json=config)
    assert json.loads(params)["tuning_split"] == tuning

    assert run_component(
        "train_and_register", development=development, holdout=holdout, source_sha256=sha,
        best_params_json=params,
        config_json=config, experiment="test", register_name="credit", alias="challenger",
        mlflow_tracking_uri="file:///unused", mlflow_s3_endpoint_url="", aws_access_key_id="test",
        aws_secret_access_key="test", n_bootstrap=8,
    ) == "test-run"
    assert registration.aliases["challenger"] == "2"
    assert_signature_only(registration)
    lineage = json.loads((registration.root / "lineage.json").read_text())
    assert lineage["splits"]["tuning"] == tuning
    assert lineage["splits"]["holdout"] == row_identity(outer)
    assert registration.tags["validation.evidence"] == "independent_outer_holdout"
    assert set(outer.index).isdisjoint(tune_train.index.union(tune_validation.index))
    assert len(pd.read_parquet(registration.root / "staging/holdout.parquet")) == len(outer)


def test_local_registration_aliases_a_complete_bundle(registration, tmp_path, monkeypatch):
    from promoter.bundle import verify_bundle

    config = tmp_path / "config.json"
    config.write_text(json.dumps({"hyperparameters": {"n_estimators": 3, "max_depth": 2}}))
    monkeypatch.setattr(sys, "argv", ["train_register", "--data", str(registration.csv), "--config", str(config),
                                    "--alias", "challenger"])
    assert train_register.main() == 0
    assert registration.aliases["challenger"] == "2"
    assert verify_bundle(registration.root / "serving")["n_features"] == len(registration.features.columns)
    assert_signature_only(registration)
