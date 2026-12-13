import os

from kfp import dsl
from kfp import kubernetes
from kfp.dsl import component, Input, Output, Dataset


@component(
    # CRQ_KFP_FETCH_IMAGE: a lab with no route to Docker Hub reuses the trainer image (same Python) for the fetch step.
    base_image=os.environ.get("CRQ_KFP_FETCH_IMAGE", "python:3.11-slim"),
    packages_to_install=["boto3==1.40.26"],
)
def fetch_minio_snapshot(
    s3_endpoint: str,
    bucket: str,
    object_key: str,
    aws_access_key_id: str,
    aws_secret_access_key: str,
    output_csv: Output[Dataset],
):
    """
    Download a CSV from MinIO/S3 into the provided artifact path.
    The artifact is then passed to downstream steps.
    """
    import os
    import sys
    import boto3
    import botocore

    access_key = aws_access_key_id or os.getenv("AWS_ACCESS_KEY_ID", "")
    secret_key = aws_secret_access_key or os.getenv("AWS_SECRET_ACCESS_KEY", "")
    if not access_key or not secret_key:
        raise RuntimeError("S3 credentials must come from the injected AWS environment or explicit manual parameters")

    # Verify the server certificate against the system store or the bundle named by AWS_CA_BUNDLE. Plain http endpoints
    # (the in-cluster MinIO default) are unaffected.
    session = boto3.session.Session()
    s3 = session.client(
        service_name="s3",
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        endpoint_url=s3_endpoint,
        config=botocore.client.Config(signature_version="s3v4"),
        verify=os.getenv("AWS_CA_BUNDLE") or True,
    )
    local_path = output_csv.path
    # Ensure parent dir exists
    os.makedirs(os.path.dirname(local_path), exist_ok=True)

    # Helpful diagnostics before download
    print(f"[fetch_minio_snapshot] endpoint={s3_endpoint} bucket={bucket} key={object_key}")
    try:
        # Validate bucket exists
        s3.head_bucket(Bucket=bucket)
    except Exception as e:
        print(f"[fetch_minio_snapshot] head_bucket failed: {e}", file=sys.stderr)
        raise

    try:
        s3.download_file(bucket, object_key, local_path)
        print(f"[fetch_minio_snapshot] downloaded to {local_path} ({os.path.getsize(local_path)} bytes)")
    except Exception as e:
        print(f"[fetch_minio_snapshot] download failed: {e}", file=sys.stderr)
        # Optional: list bucket keys prefix to aid debugging
        try:
            prefix = os.path.dirname(object_key).rstrip('/')
            if prefix:
                resp = s3.list_objects_v2(Bucket=bucket, Prefix=prefix)
            else:
                resp = s3.list_objects_v2(Bucket=bucket, MaxKeys=20)
            keys = [c.get('Key') for c in (resp.get('Contents') or [])]
            print(f"[fetch_minio_snapshot] sample keys under '{prefix or bucket}': {keys[:10]}")
        except Exception as le:
            print(f"[fetch_minio_snapshot] listing keys failed too: {le}", file=sys.stderr)
        raise


@component(
    base_image=os.environ.get("CRQ_KFP_TRAINER_IMAGE", "credit-risk-kfp-trainer:dev"),
    packages_to_install=["pandas==2.2.2", "pyarrow==15.0.2", "scikit-learn==1.5.1"],
)
def split_training_snapshot(
    data: Input[Dataset],
    config_json: str,
    entity_key: str,
    development: Output[Dataset],
    holdout: Output[Dataset],
) -> str:
    import json
    from pathlib import Path
    from pipeline_splits import split_snapshot

    dev_rows, holdout_rows, source_sha = split_snapshot(data.path, json.loads(config_json or "{}"), entity_key)
    Path(development.path).parent.mkdir(parents=True, exist_ok=True)
    Path(holdout.path).parent.mkdir(parents=True, exist_ok=True)
    dev_rows.to_parquet(development.path, index=True)
    holdout_rows.to_parquet(holdout.path, index=True)
    return source_sha


@component(
    # Match Ray cluster runtime (Ray 2.31.0 on Python 3.9)
    base_image=os.environ.get("CRQ_KFP_RAY_IMAGE", "credit-risk-kfp-ray:dev"),
    packages_to_install=[
        "ray[tune]==2.31.0",
        "pyarrow==15.0.2",
        "pandas==2.2.2",
        "numpy==1.26.4",
        "scikit-learn==1.5.1",
        "xgboost==2.1.0",
    ],
)
def ray_tune_hyperparams(
    data: Input[Dataset],
    config_json: str = "{}",
    num_samples: int = 12,
    cpus_per_trial: float = 1.0,
    gpus_per_trial: float = 0.0,
    ray_address: str = "",
) -> str:
    """
    Distributed (or parallel) hyperparameter tuning using Ray Tune.
    - If `ray_address` is provided, connects to an existing Ray cluster (e.g., KubeRay);
      otherwise starts a local Ray runtime inside the pod and parallelizes across CPUs.
    Returns best params as JSON.
    """
    import json
    import os
    import ray
    import pandas as pd
    from ray.tune.schedulers import ASHAScheduler
    from feature_preprocessing import load_feature_set, select_training_data
    from pipeline_splits import row_identity, tuning_split

    cfg = json.loads(config_json) if config_json else {}
    train_rows, validation_rows = tuning_split(pd.read_parquet(data.path))
    split_identities = {"train": row_identity(train_rows), "validation": row_identity(validation_rows)}
    feature_set = load_feature_set(cfg.get("feature_set_version"))
    train = select_training_data(train_rows, feature_set)
    validation = select_training_data(validation_rows, feature_set)
    del train_rows, validation_rows

    # Connect/start Ray
    if ray_address:
        ray.init(address=ray_address, ignore_reinit_error=True, namespace=os.getenv("RAY_NAMESPACE", "kfp"))
    else:
        ray.init(ignore_reinit_error=True)

    base = cfg.get("base_params", dict(
        subsample=0.8,
        colsample_bytree=0.8,
        eval_metric="logloss",
        n_jobs=-1,
        random_state=42,
    ))

    # Define search space
    from ray import tune

    # Objective function for Ray Tune
    def train_eval(config, train, validation):
        from sklearn.metrics import roc_auc_score
        from sklearn.pipeline import Pipeline
        from xgboost import XGBClassifier
        from ray.air import session

        from feature_preprocessing import build_preprocessor
        X_train, y_train = train
        X_val, y_val = validation
        pre = build_preprocessor(feature_set=feature_set)

        # Build model with current config
        params = {
            **base,
            "n_estimators": int(config.get("n_estimators", 300)),
            "max_depth": int(config.get("max_depth", 4)),
            "learning_rate": float(config.get("learning_rate", 0.05)),
            "min_child_weight": int(config.get("min_child_weight", 1)),
            "gamma": float(config.get("gamma", 0.0)),
        }
        model = Pipeline([("pre", pre), ("clf", XGBClassifier(**params))])
        model.fit(X_train, y_train)
        proba = model.predict_proba(X_val)[:, 1]
        auc = float(roc_auc_score(y_val, proba))
        session.report({"auc": auc})

    ray_search = cfg.get("ray_search", {
        "n_estimators": [200, 600],
        "max_depth": [3, 9],
        "learning_rate": [0.01, 0.2],
        "min_child_weight": [1, 6],
        "gamma": [0.0, 0.3]
    })
    
    search_space = {
        "n_estimators": tune.randint(ray_search["n_estimators"][0], ray_search["n_estimators"][1]),
        "max_depth": tune.randint(ray_search["max_depth"][0], ray_search["max_depth"][1]),
        "learning_rate": tune.loguniform(ray_search["learning_rate"][0], ray_search["learning_rate"][1]),
        "min_child_weight": tune.randint(ray_search["min_child_weight"][0], ray_search["min_child_weight"][1]),
        "gamma": tune.uniform(ray_search["gamma"][0], ray_search["gamma"][1]),
    }

    # The Ray object store gives remote workers the two development partitions.
    trainable = tune.with_parameters(train_eval, train=train, validation=validation)
    trainable = tune.with_resources(trainable, {"cpu": cpus_per_trial, "gpu": gpus_per_trial})
    scheduler = ASHAScheduler(max_t=1, grace_period=1, reduction_factor=2)
    tuner = tune.Tuner(
        trainable,
        tune_config=tune.TuneConfig(
            metric="auc",
            mode="max",
            num_samples=num_samples,
            scheduler=scheduler,
        ),
        param_space=search_space,
    )
    results = tuner.fit()
    best = results.get_best_result(metric="auc", mode="max")
    best_cfg = best.config or {}
    mapped = {
        "n_estimators": int(best_cfg.get("n_estimators", 300)),
        "max_depth": int(best_cfg.get("max_depth", 4)),
        "learning_rate": float(best_cfg.get("learning_rate", 0.05)),
        "min_child_weight": int(best_cfg.get("min_child_weight", 1)),
        "gamma": float(best_cfg.get("gamma", 0.0)),
    }
    mapped["feature_set_sha256"] = feature_set.digest
    mapped["tuning_split"] = split_identities
    return json.dumps(mapped)


@component(
    base_image=os.environ.get("CRQ_KFP_TRAINER_IMAGE", "credit-risk-kfp-trainer:dev"),
    packages_to_install=[
        "pandas==2.2.2",
        "numpy==1.26.4",
        "scikit-learn==1.5.1",
        "xgboost==2.1.0",
        "mlflow==2.14.3",
        "setuptools==80.9.0",  # MLflow 2.14 imports pkg_resources.
        "boto3==1.40.26",
        "pyyaml==6.0.1",
        "pyarrow==15.0.2",
    ],
)
def train_and_register(
    development: Input[Dataset],
    holdout: Input[Dataset],
    source_sha256: str,
    best_params_json: str,
    experiment: str,
    register_name: str,
    alias: str,
    mlflow_tracking_uri: str,
    mlflow_s3_endpoint_url: str,
    aws_access_key_id: str,
    aws_secret_access_key: str,
    config_json: str = "{}",
    entity_key: str = "SK_ID_CURR",
    n_bootstrap: int = 1000,
    ci_level: float = 0.95,
    decision_threshold: float = 0.3,
) -> str:
    """
    Train with provided params and register to MLflow.
    Evaluates metrics using bootstrap resampling to produce confidence intervals.
    Logs the sklearn model, feast_metadata.yaml, and the serving bundle under ``serving/``
    (booster, frozen preprocessing, reason map, golden rows; see training/serving_export.py).
    ``alias`` is ``champion``, ``challenger`` or empty (register only).
    """
    import os
    import json
    import tempfile
    import shutil
    import platform
    from pathlib import Path
    import yaml
    import numpy as np
    import pandas as pd
    from sklearn.pipeline import Pipeline
    from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score, precision_score, recall_score
    from xgboost import XGBClassifier
    import mlflow
    import mlflow.sklearn
    import feature_catalog
    import feature_preprocessing
    import preprocessing
    from feature_catalog.catalog import Catalog, load_set_status
    from feature_preprocessing import build_preprocessor, ece_score, load_feature_set, select_training_data
    from serving_export import export_serving_artifacts
    from pipeline_splits import validation_evidence_tags, verify_split_lineage
    from registration_artifacts import registration_signature
    from lineage_digest import stage_frame, stage_holdout
    import sklearn
    import xgboost

    def bootstrap_evaluate(y_true, y_proba, n_bootstrap, ci_level, threshold):
        """Compute metrics with bootstrap confidence intervals.

        Resamples the test set predictions with replacement ``n_bootstrap``
        times and computes AUC, accuracy, precision, and recall on each
        sample.  Returns point estimates and CI bounds for every metric.
        """
        rng = np.random.RandomState(42)
        n = len(y_true)
        y_true = np.asarray(y_true)
        y_proba = np.asarray(y_proba)
        y_pred = (y_proba >= threshold).astype(int)

        aucs, accs, precisions, recalls = [], [], [], []

        for _ in range(n_bootstrap):
            idx = rng.randint(0, n, size=n)
            bt_true = y_true[idx]
            bt_proba = y_proba[idx]
            bt_pred = y_pred[idx]

            # Skip degenerate samples (single class)
            if len(np.unique(bt_true)) < 2:
                continue

            aucs.append(float(roc_auc_score(bt_true, bt_proba)))
            accs.append(float((bt_pred == bt_true).mean()))
            precisions.append(float(precision_score(bt_true, bt_pred, zero_division=0)))
            recalls.append(float(recall_score(bt_true, bt_pred, zero_division=0)))

        alpha = 1 - ci_level
        lo = alpha / 2 * 100
        hi = (1 - alpha / 2) * 100

        def summarize(values):
            arr = np.array(values)
            return {
                "mean": float(np.mean(arr)),
                "std": float(np.std(arr)),
                "lower": float(np.percentile(arr, lo)),
                "upper": float(np.percentile(arr, hi)),
            }

        return {
            "auc": summarize(aucs),
            "accuracy": summarize(accs),
            "precision": summarize(precisions),
            "recall": summarize(recalls),
        }

    os.environ["MLFLOW_TRACKING_URI"] = mlflow_tracking_uri
    os.environ["MLFLOW_S3_ENDPOINT_URL"] = mlflow_s3_endpoint_url
    access_key = aws_access_key_id or os.getenv("AWS_ACCESS_KEY_ID", "")
    secret_key = aws_secret_access_key or os.getenv("AWS_SECRET_ACCESS_KEY", "")
    if not access_key or not secret_key:
        raise RuntimeError("S3 credentials must come from the injected AWS environment or explicit manual parameters")
    os.environ["AWS_ACCESS_KEY_ID"] = access_key
    os.environ["AWS_SECRET_ACCESS_KEY"] = secret_key

    cfg = json.loads(config_json) if config_json else {}
    feature_set = load_feature_set(cfg.get("feature_set_version"))
    set_status = load_set_status(feature_set.version)
    catalog = Catalog.load()
    catalog_check = catalog.check_set(feature_set.columns, set_status)
    if not catalog_check.ok:
        raise ValueError(
            f"Feature set {feature_set.version} ({set_status}) fails the catalog check: "
            f"unresolved={list(catalog_check.unresolved)} protected={list(catalog_check.protected_used)}"
        )
    features = feature_set.columns
    cat_cols = feature_set.group("cat")
    num_cols = [column for column in features if column not in cat_cols]
    development_frame = pd.read_parquet(development.path)
    raw_df = pd.read_parquet(holdout.path)
    X_train, y_train = select_training_data(development_frame, feature_set)
    X_test, y_test = select_training_data(raw_df, feature_set)
    pre = build_preprocessor(feature_set=feature_set)

    base = cfg.get("base_params", dict(
        subsample=0.8,
        colsample_bytree=0.8,
        eval_metric="logloss",
        n_jobs=-1,
        random_state=42,
    ))

    params = json.loads(best_params_json) if best_params_json else {}
    splits = verify_split_lineage(development_frame, raw_df, params.pop("tuning_split", None))
    tuned_digest = params.pop("feature_set_sha256", None)
    if tuned_digest is not None and tuned_digest != feature_set.digest:
        raise ValueError("Feature set changed between tuning and registration")
    base.update(params)
    clf = XGBClassifier(**base)
    pipe = Pipeline([("pre", pre), ("clf", clf)])

    pipe.fit(X_train, y_train)
    proba = pipe.predict_proba(X_test)[:, 1]

    # Point estimates
    auc = float(roc_auc_score(y_test, proba))
    preds = (proba >= decision_threshold).astype(int)
    accuracy = float((preds == y_test.to_numpy()).mean())

    # Bootstrap confidence intervals
    print(f"Running {n_bootstrap} bootstrap iterations for {ci_level*100:.0f}% CI...")
    boot = bootstrap_evaluate(y_test.to_numpy(), proba, n_bootstrap, ci_level, decision_threshold)
    print(f"  AUC: {auc:.4f} [{boot['auc']['lower']:.4f}, {boot['auc']['upper']:.4f}]")
    print(f"  Accuracy@{decision_threshold}: {accuracy:.4f} [{boot['accuracy']['lower']:.4f}, {boot['accuracy']['upper']:.4f}]")
    print(f"  Precision@{decision_threshold}: {boot['precision']['mean']:.4f} [{boot['precision']['lower']:.4f}, {boot['precision']['upper']:.4f}]")
    print(f"  Recall@{decision_threshold}: {boot['recall']['mean']:.4f} [{boot['recall']['lower']:.4f}, {boot['recall']['upper']:.4f}]")

    mlflow.set_experiment(experiment)
    with mlflow.start_run() as run:
        lineage_frame = X_train.copy()
        lineage_frame["TARGET"] = y_train.to_numpy()
        lineage_root = Path(tempfile.mkdtemp(prefix="crq-lineage-"))
        lineage = stage_frame(lineage_frame, lineage_root)
        holdout_frame = X_test.copy()
        holdout_frame["TARGET"] = y_test.to_numpy()
        lineage["holdout"] = stage_holdout(holdout_frame, lineage_root)
        lineage.update({
            "splits": splits,
            "code": {"git_commit": os.environ.get("GIT_COMMIT", "unknown"),
                     "image_digest": os.environ.get("IMAGE_DIGEST", "unknown"),
                     "seed": 42,
                     "libraries": {"python": platform.python_version(), "pandas": pd.__version__,
                                   "scikit_learn": sklearn.__version__, "xgboost": xgboost.__version__}},
            "transform": {"feature_set_version": feature_set.version,
                          "feature_set_sha256": feature_set.digest,
                          "dbt_git_sha": os.environ.get("DBT_GIT_SHA"),
                          "dbt_run_id": os.environ.get("DBT_RUN_ID")},
            "dataset": {**lineage["dataset"], "event_time": {"from": None, "to": None},
                        "system_cutoff": os.environ.get("DATA_SYSTEM_CUTOFF"),
                        "source_tables": [], "mutable_sources": [], "query_sha256": None,
                        "source_file_sha256": source_sha256},
        })
        mlflow.log_dict(lineage, "lineage.json")
        mlflow.log_artifact(str(lineage_root / "profile.json"), artifact_path="lineage")
        mlflow.log_artifact(str(lineage_root / "training.parquet"), artifact_path="staging")
        mlflow.log_artifact(str(lineage_root / "holdout.parquet"), artifact_path="staging")
        mlflow.set_tags({
            **validation_evidence_tags(),
            "dataset_digest": lineage["dataset"]["digest"],
            "git_commit": lineage["code"]["git_commit"],
            "feature_set_sha256": feature_set.digest,
            "dbt_run_id": lineage["transform"]["dbt_run_id"] or "unknown",
            "data_cutoff": lineage["dataset"]["system_cutoff"] or "unknown",
        })
        shutil.rmtree(lineage_root, ignore_errors=True)
        mlflow.log_params(base)
        mlflow.log_params({
            "n_bootstrap": n_bootstrap,
            "ci_level": ci_level,
            "decision_threshold": decision_threshold,
        })

        # Point estimates
        mlflow.log_metric("auc", auc)
        mlflow.log_metric("accuracy", accuracy)

        # Bootstrap CI for each metric
        for metric_name, stats in boot.items():
            mlflow.log_metric(f"{metric_name}_mean", stats["mean"])
            mlflow.log_metric(f"{metric_name}_std", stats["std"])
            mlflow.log_metric(f"{metric_name}_ci_lower", stats["lower"])
            mlflow.log_metric(f"{metric_name}_ci_upper", stats["upper"])

        # Validation report; the model version tag validation.approved stays a human step.
        y_np = y_test.to_numpy()
        aucpr = float(average_precision_score(y_np, proba))
        brier = float(brier_score_loss(y_np, proba))
        ece = float(ece_score(y_np, proba))
        mlflow.log_metric("aucpr", aucpr)
        mlflow.log_metric("brier", brier)
        mlflow.log_metric("ece", ece)

        from validation import fairness as fairness_validation
        from validation import model_checks
        from validation import report as validation_report
        validation_report.log_to_mlflow(mlflow, validation_report.build_report(y_np, proba))
        checks = model_checks.run(lambda frame: pipe.predict_proba(frame)[:, 1], X_test, y_np, proba)
        model_checks.log_to_mlflow(mlflow, checks)

        audit_cols = [c for c in ("CODE_GENDER",) if c in raw_df.columns]
        audit_test = raw_df.loc[X_test.index, audit_cols] if audit_cols else None
        fairness_report = fairness_validation.evaluate_fairness(y_np, proba, X_test, audit_df=audit_test)
        protected_defs = [
            name for name in catalog.names()
            if catalog.definition(name).sensitivity == "protected" and name not in features
        ]
        model_card_md = fairness_validation.render_model_card(
            model_name=register_name,
            model_type="xgboost",
            feature_set_version=feature_set.version,
            feature_set_sha256=feature_set.digest,
            n_features=len(features),
            protected_excluded=protected_defs,
            dataset_digest=lineage["dataset"]["digest"],
            train_rows=len(X_train),
            holdout_rows=len(X_test),
            metrics_summary={"auc": auc, "aucpr": aucpr, "brier": brier, "ece": ece},
            fairness_report=fairness_report,
            git_commit=lineage["code"]["git_commit"],
        )
        threshold_policy_md = fairness_validation.render_threshold_policy(y_np, proba, eval_threshold=decision_threshold)
        fairness_validation.log_to_mlflow(mlflow, fairness_report, model_card_md, threshold_policy_md)

        mlflow.sklearn.log_model(
            sk_model=pipe,
            artifact_path="model",
            signature=registration_signature(X_train, cat_cols),
            # Ship the catalog with the module so load_feature_set() works wherever the model is loaded.
            code_paths=[
                feature_preprocessing.__file__,
                os.path.dirname(feature_catalog.__file__),
                os.path.dirname(preprocessing.__file__),
            ],
            registered_model_name=register_name,
        )
        mlflow.log_dict(feature_set.manifest(), "model/feature_set.json")
        feast_metadata = {
            "feature_set_version": feature_set.version,
            "feature_set_sha256": feature_set.digest,
            "selected_features": [f.lower() for f in features],  # Features the model needs (serving discovers which views have them)
            "entity_key": entity_key.lower(),  # Entity key for Feast queries
            "num_features": len(features),
            "categorical_features": [c.lower() for c in cat_cols],
            "numerical_features": [c.lower() for c in num_cols],
            "model_signature": {
                "inputs": list(X_train.columns),
                "output": "binary_classification",
            },
            "training_date": pd.Timestamp.now().isoformat(),
        }
        # Run-root copy is what the current scoring service and Bento builder read; the copy under
        # serving/ travels with the bundle that replaces them.
        # A pipeline pod runs as a non-root user with a read-only working directory: write under a temp directory.
        meta_dir = tempfile.mkdtemp()
        feast_metadata_file = os.path.join(meta_dir, "feast_metadata.yaml")
        with open(feast_metadata_file, "w") as f:
            yaml.dump(feast_metadata, f, default_flow_style=False)
        mlflow.log_artifact(feast_metadata_file)
        with tempfile.TemporaryDirectory() as workdir:
            bundle = os.path.join(workdir, "serving")
            manifest = export_serving_artifacts(
                pipe, X_test, bundle,
                feature_set_sha256=feature_set.digest,
                feast_metadata_path=feast_metadata_file,
                reference_frame=X_train,
            )
            mlflow.log_artifacts(bundle, artifact_path="serving")
        print(f"Logged serving bundle ({manifest['n_features']} features, {manifest['golden_rows']} golden rows)")

        # Log bootstrap summary as artifact for detailed review
        boot_summary = {
            "n_bootstrap": n_bootstrap,
            "ci_level": ci_level,
            "decision_threshold": decision_threshold,
            "metrics": boot,
        }
        bootstrap_file = os.path.join(meta_dir, "bootstrap_metrics.yaml")
        with open(bootstrap_file, "w") as f:
            yaml.dump(boot_summary, f, default_flow_style=False)
        mlflow.log_artifact(bootstrap_file)

        print(f"Logged feast_metadata.yaml with {len(features)} features")
        print(f"Logged bootstrap_metrics.yaml ({n_bootstrap} iterations, {ci_level*100:.0f}% CI)")

        client = mlflow.tracking.MlflowClient()
        version = next(
            (v.version for v in client.search_model_versions(f"name='{register_name}'")
             if v.run_id == run.info.run_id),
            None,
        )
        if version is None:
            if alias:
                raise RuntimeError(f"No registered version found for run {run.info.run_id}")
        else:
            version_tags = {
                **validation_evidence_tags(),
                "dataset_digest": lineage["dataset"]["digest"],
                "git_commit": lineage["code"]["git_commit"],
                "feature_set_sha256": feature_set.digest,
                "dbt_run_id": lineage["transform"]["dbt_run_id"] or "unknown",
                "data_cutoff": lineage["dataset"]["system_cutoff"] or "unknown",
                model_checks.TAG: "passed" if checks["passed"] else "failed",
                **fairness_validation.tags_for_version(fairness_report),
            }
            for tag, value in version_tags.items():
                client.set_model_version_tag(register_name, str(version), tag, str(value))
            if alias:
                client.set_registered_model_alias(register_name, alias, version)
                print(f"Set alias '{alias}' -> version {version}")
            else:
                print(f"No alias set: model version {version} registered with governed lineage & fairness tags")
        return run.info.run_id


import json
import yaml

_config_path = os.path.join(os.path.dirname(__file__), "training_param.yaml")
try:
    with open(_config_path, "r") as f:
        DEFAULT_CONFIG_JSON = json.dumps(yaml.safe_load(f))
except Exception:
    DEFAULT_CONFIG_JSON = "{}"

@dsl.pipeline(name="credit-risk-training-pipeline")
def training_pipeline(
    config_json: str = DEFAULT_CONFIG_JSON,
    s3_endpoint: str = "http://training-minio.training-data.svc.cluster.local:9000",
    bucket: str = "training-data",
    object_key: str = "snapshots/ds=2025-09-19/loan_applications.csv",
    mlflow_tracking_uri: str = "http://mlflow.model-registry.svc.cluster.local:80",
    mlflow_s3_endpoint_url: str = "http://minio.model-registry.svc.cluster.local:9000",
    aws_access_key_id: str = "",
    aws_secret_access_key: str = "",
    experiment: str = "credit-risk",
    register_name: str = "credit_risk_model",
    alias: str = "",  # "champion" or "challenger" points that registered-model alias at the new version; empty registers only
    # Ray tuning parameters (exposed in UI)
    ray_address: str = "",  # run locally by default for faster POC
    ray_num_samples: int = 1,  # Reduced from 4 for faster training
    ray_cpus_per_trial: float = 1,
    ray_gpus_per_trial: float = 0.0,
    entity_key: str = "sk_id_curr",  # Changed to lowercase to invalidate cache
    # Bootstrap evaluation parameters
    n_bootstrap: int = 1000,
    ci_level: float = 0.95,
    decision_threshold: float = 0.3,
):
    snap = fetch_minio_snapshot(
        s3_endpoint=s3_endpoint,
        bucket=bucket,
        object_key=object_key,
        aws_access_key_id=aws_access_key_id,
        aws_secret_access_key=aws_secret_access_key,
    ).set_caching_options(False)
    kubernetes.use_secret_as_env(
        snap,
        secret_name=os.getenv("KFP_TRAINING_CREDENTIALS_SECRET", "training-s3-credentials"),
        secret_key_to_env={
            "AWS_ACCESS_KEY_ID": "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY": "AWS_SECRET_ACCESS_KEY",
        },
    )
    split = split_training_snapshot(
        data=snap.outputs["output_csv"], config_json=config_json, entity_key=entity_key,
    ).set_caching_options(False)
    # Parallel/distributed tuning via Ray (connect to an external cluster by setting `ray_address` in UI)
    tune = ray_tune_hyperparams(
        data=split.outputs["development"],
        config_json=config_json,
        num_samples=ray_num_samples,
        cpus_per_trial=ray_cpus_per_trial,
        gpus_per_trial=ray_gpus_per_trial,
        ray_address=ray_address,
    ).set_caching_options(False)
    train = train_and_register(
        development=split.outputs["development"],
        holdout=split.outputs["holdout"],
        source_sha256=split.outputs["Output"],
        best_params_json=tune.output,
        config_json=config_json,
        experiment=experiment,
        register_name=register_name,
        alias=alias,
        mlflow_tracking_uri=mlflow_tracking_uri,
        mlflow_s3_endpoint_url=mlflow_s3_endpoint_url,
        aws_access_key_id=aws_access_key_id,
        aws_secret_access_key=aws_secret_access_key,
        entity_key=entity_key,
        n_bootstrap=n_bootstrap,
        ci_level=ci_level,
        decision_threshold=decision_threshold,
    ).set_caching_options(False)
    kubernetes.use_secret_as_env(
        train,
        # The model registry's object store has its own keys: set KFP_REGISTRY_CREDENTIALS_SECRET where it is not the snapshot store.
        secret_name=os.getenv("KFP_REGISTRY_CREDENTIALS_SECRET") or os.getenv("KFP_TRAINING_CREDENTIALS_SECRET", "training-s3-credentials"),
        secret_key_to_env={
            "AWS_ACCESS_KEY_ID": "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY": "AWS_SECRET_ACCESS_KEY",
        },
    )
