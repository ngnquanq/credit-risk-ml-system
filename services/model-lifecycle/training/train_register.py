#!/usr/bin/env python3
"""
Local reproducible training entrypoint for the portfolio platform.

Train a preprocessing + model pipeline and register it to MLflow.

Defaults are aligned to the features you fetch from Feast in serving.

Usage (with MLflow stack up):
  export MLFLOW_TRACKING_URI=http://localhost:5000
  export MLFLOW_S3_ENDPOINT_URL=http://localhost:9006
  export AWS_ACCESS_KEY_ID=<set-local-minio-access-key>
  export AWS_SECRET_ACCESS_KEY=<set-local-minio-secret>

  python services/model-lifecycle/training/train_register.py \
    --data data/complete_feature_dataset.csv \
    --register-name credit_risk_model \
    --experiment credit-risk \
    --alias champion
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional

import json
import shutil
import tempfile
from datetime import datetime, timezone

import pandas as pd
from sklearn.calibration import CalibratedClassifierCV
from sklearn.metrics import (
    average_precision_score,
    brier_score_loss,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline
from xgboost import XGBClassifier
from loguru import logger

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "contracts"))
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "libs"))
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # services/model-lifecycle: the validation package
    from feature_catalog.catalog import Catalog, load_set_status
    from feature_preprocessing import build_preprocessor, ece_score, load_feature_set, select_training_data
    from lineage import stage_frame, stage_holdout
    from registration_artifacts import registration_signature
    from serving_export import export_serving_artifacts
else:
    from feature_catalog.catalog import Catalog, load_set_status
    from .feature_preprocessing import build_preprocessor, ece_score, load_feature_set, select_training_data
    from .lineage import stage_frame, stage_holdout
    from .registration_artifacts import registration_signature
    from .serving_export import export_serving_artifacts


try:
    from catboost import CatBoostClassifier
    CATBOOST_AVAILABLE = True
except ImportError:
    CATBOOST_AVAILABLE = False



def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Train + register model to MLflow")
    p.add_argument("--data", required=True, help="Path to complete_feature_dataset.csv")
    p.add_argument("--feature-set", help="Packaged feature-set version (default: legacy-v1)")
    p.add_argument("--config", default=None,
                   help="Path to best_model_config.json from services/model-lifecycle/training/model_pipeline.py. "
                        "When provided, overrides hardcoded hyperparameters.")
    p.add_argument("--experiment", default="credit-risk", help="MLflow experiment name")
    p.add_argument("--register-name", default="credit_risk_model", help="MLflow registered model name")
    p.add_argument("--alias", choices=("champion", "challenger"), default=None,
                   help="Assign a serving alias after the complete serving bundle is verified")
    p.add_argument("--test-size", type=float, default=0.2)
    p.add_argument("--random-state", type=int, default=42)
    return p


def main() -> int:

    logger.remove()
    logger.add(lambda msg: print(msg, end=""), level="INFO")
    args = build_parser().parse_args()

    model_config = {}
    # ── Load model config (from services/model-lifecycle/training/model_pipeline.py output) ──────────
    if args.config:
        model_config = json.loads(Path(args.config).read_text())
        MODEL_TYPE        = model_config.get("model_type", "xgboost")
        MODEL_PARAMS      = dict(model_config["hyperparameters"])
        CALIBRATION_METHOD: Optional[str] = model_config.get("calibration_method")
        THRESHOLD         = float(model_config.get("threshold", 0.3))
        logger.info(
            f"Loaded config from {args.config}\n"
            f"   model={MODEL_TYPE}  calibration={CALIBRATION_METHOD}  threshold={THRESHOLD}\n"
            + (f"   CV AUC (dev) = {float(model_config['cv_auc_mean']):.4f} "
               f"± {float(model_config.get('cv_auc_std', 0)):.4f}\n" if "cv_auc_mean" in model_config else "")
        )
    else:
        MODEL_TYPE        = "xgboost"
        MODEL_PARAMS      = {
            "n_estimators": 300, "max_depth": 4, "learning_rate": 0.05,
            "subsample": 0.8, "colsample_bytree": 0.8,
        }
        CALIBRATION_METHOD = None
        THRESHOLD          = 0.3
        logger.warning(
            "No --config provided. Using hardcoded fallback XGBoost params.\n"
            "   Run services/model-lifecycle/training/model_pipeline.py first to generate best_model_config.json.\n"
        )

    logger.info(f"Loading data from: {args.data}\n")
    df = pd.read_csv(args.data)
    feature_set = load_feature_set(args.feature_set or model_config.get("feature_set_version"))
    expected_digest = model_config.get("feature_set_sha256")
    if expected_digest and feature_set.digest != expected_digest:
        raise ValueError("Feature set differs from the one used to tune the model")
    set_status = load_set_status(feature_set.version)
    catalog = Catalog.load()
    catalog_check = catalog.check_set(feature_set.columns, set_status)
    if not catalog_check.ok:
        raise ValueError(
            f"Feature set {feature_set.version} ({set_status}) fails the catalog check: "
            f"unresolved={list(catalog_check.unresolved)} protected={list(catalog_check.protected_used)}"
        )
    if catalog_check.protected_used:
        logger.warning(
            f"Feature set {feature_set.version} is legacy and uses protected attributes "
            f"{list(catalog_check.protected_used)}. Train new candidates with --feature-set v2-no-gender.\n"
        )
    features = feature_set.columns
    logger.info("Validating columns present and splitting features/target\n")
    try:
        X, y = select_training_data(df, feature_set)
    except ValueError as exc:
        raise ValueError(f"{exc} ({args.data})") from exc
    cat_cols = feature_set.group("cat")
    num_cols = [column for column in features if column not in cat_cols]

    logger.info("Train/test split (stratified)")
    X_train, X_test, y_train, y_test = train_test_split(
        X, y, test_size=args.test_size, random_state=args.random_state, stratify=y
    )
    logger.info(f"   Train: {X_train.shape}, Test: {X_test.shape}\n")

    logger.info("Building the preprocessor (clip + impute + encode)")
    pre = build_preprocessor(feature_set=feature_set)

    # ── Construct classifier ─────────────────────────────────────────────────
    if MODEL_TYPE == "catboost":
        if not CATBOOST_AVAILABLE:
            raise ImportError(
                "CatBoost not installed but config requests it. "
                "Run: pip install catboost"
            )
        cat_params = {k: v for k, v in MODEL_PARAMS.items() if k != "scale_pos_weight"}
        scale_pw = MODEL_PARAMS.get("scale_pos_weight",
                                     float((y_train == 0).sum() / max((y_train == 1).sum(), 1)))
        clf = CatBoostClassifier(
            **cat_params,
            class_weights=[1.0, scale_pw],
            verbose=False,
            random_seed=args.random_state,
        )
        logger.info(f"Estimator: CatBoost  params={cat_params}")
    else:
        clf = XGBClassifier(
            **MODEL_PARAMS,
            eval_metric="logloss",
            n_jobs=-1,
            random_state=args.random_state,
        )
        logger.info(f"Estimator: XGBoost  params={MODEL_PARAMS}")

    pipe: Pipeline | CalibratedClassifierCV = Pipeline([("pre", pre), ("clf", clf)])

    if CALIBRATION_METHOD:
        logger.info(f"Wrapping in CalibratedClassifierCV (method={CALIBRATION_METHOD}, cv=5)")
        pipe = CalibratedClassifierCV(pipe, method=CALIBRATION_METHOD, cv=5)

    logger.info("Training pipeline...")
    pipe.fit(X_train, y_train)
    logger.info("Training complete")
    
    logger.info("Evaluating metrics on test set")
    proba = pipe.predict_proba(X_test)[:, 1]
    y_np  = y_test.to_numpy()

    # Threshold < 0.5 prioritises recall over precision — a missed default (FN) incurs
    # higher expected loss than a declined creditworthy applicant (FP).
    preds     = (proba >= THRESHOLD).astype(int)
    auc       = roc_auc_score(y_np, proba)
    aucpr     = average_precision_score(y_np, proba)
    brier     = brier_score_loss(y_np, proba)
    ece       = ece_score(y_np, proba)
    acc       = float((preds == y_np).mean())
    precision = precision_score(y_np, preds, zero_division=0)
    recall    = recall_score(y_np, preds, zero_division=0)
    f1        = f1_score(y_np, preds, zero_division=0)

    logger.info(f"   AUC-ROC:   {auc:.4f}")
    logger.info(f"   AUC-PR:    {aucpr:.4f}")
    logger.info(f"   Brier:     {brier:.4f}  (lower = better calibrated probabilities)")
    logger.info(f"   ECE:       {ece:.4f}  (mean calibration gap across 10 bins)")
    logger.info(f"   Threshold: {THRESHOLD}")
    logger.info(f"   Precision: {precision:.4f}  (of predicted defaults, how many are real)")
    logger.info(f"   Recall:    {recall:.4f}  (of real defaults, how many we caught)")
    logger.info(f"   F1:        {f1:.4f}")
    logger.info(f"   Accuracy:  {acc:.4f}\n")

    # Log to MLflow
    import mlflow
    import mlflow.sklearn

    logger.info("Logging to MLflow")
    mlflow.set_experiment(args.experiment)
    with mlflow.start_run() as run:
        # Persist only the selected model inputs and target. select_training_data
        # has already removed the source entity id and any non-feature columns.
        lineage_frame = X_train.copy()
        lineage_frame["TARGET"] = y_train.to_numpy()
        lineage_root = Path(tempfile.mkdtemp(prefix="crq-lineage-"))
        lineage = stage_frame(lineage_frame, lineage_root)
        # The held-out rows, same columns plus TARGET and no ids, for the BI development baseline (reporting-publish).
        holdout_frame = X_test.copy()
        holdout_frame["TARGET"] = y_test.to_numpy()
        lineage["holdout"] = stage_holdout(holdout_frame, lineage_root)
        import os
        import platform
        import sklearn
        import xgboost
        lineage.update({
            "code": {
                "git_commit": os.environ.get("GIT_COMMIT", "unknown"),
                "image_digest": os.environ.get("IMAGE_DIGEST", "unknown"),
                "seed": args.random_state,
                "libraries": {"python": platform.python_version(), "pandas": pd.__version__,
                              "scikit_learn": sklearn.__version__, "xgboost": xgboost.__version__},
            },
            "transform": {"feature_set_version": feature_set.version,
                          "feature_set_sha256": feature_set.digest,
                          "dbt_git_sha": os.environ.get("DBT_GIT_SHA"),
                          "dbt_run_id": os.environ.get("DBT_RUN_ID")},
            "dataset": {**lineage["dataset"], "event_time": {"from": None, "to": None},
                        "system_cutoff": os.environ.get("DATA_SYSTEM_CUTOFF"),
                        "source_tables": [], "mutable_sources": [], "query_sha256": None,
                        "source_file_sha256": __import__("hashlib").sha256(Path(args.data).read_bytes()).hexdigest()},
        })
        mlflow.log_dict(lineage, "lineage.json")
        mlflow.log_artifact(str(lineage_root / "profile.json"), artifact_path="lineage")
        mlflow.log_artifact(str(lineage_root / "training.parquet"), artifact_path="staging")
        mlflow.log_artifact(str(lineage_root / "holdout.parquet"), artifact_path="staging")
        mlflow.set_tags({
            "dataset_digest": lineage["dataset"]["digest"],
            "git_commit": lineage["code"]["git_commit"],
            "feature_set_sha256": feature_set.digest,
            "dbt_run_id": lineage["transform"]["dbt_run_id"] or "unknown",
            "data_cutoff": lineage["dataset"]["system_cutoff"] or "unknown",
        })
        shutil.rmtree(lineage_root, ignore_errors=True)
        mlflow.log_params({
            **{f"model_{k}": v for k, v in MODEL_PARAMS.items()},
            "model_type":          MODEL_TYPE,
            "calibration_method":  CALIBRATION_METHOD or "none",
            "threshold":           THRESHOLD,
            # the holdout split, so reporting-publish can rebuild it exactly when no staged holdout exists
            "random_state":        args.random_state,
            "test_size":           args.test_size,
        })
        mlflow.log_metric("auc",       float(auc))
        mlflow.log_metric("aucpr",     float(aucpr))
        mlflow.log_metric("brier",     float(brier))
        mlflow.log_metric("ece",       float(ece))
        mlflow.log_metric("precision", float(precision))
        mlflow.log_metric("recall",    float(recall))
        mlflow.log_metric("f1",        float(f1))
        mlflow.log_metric("accuracy",  float(acc))

        # Validation report: discrimination, calibration, out-of-time (not available: no application date).
        # Approval (model version tag validation.approved) is a human step and is not set here.
        from validation import report as validation_report
        validation_report.log_to_mlflow(mlflow, validation_report.build_report(y_np, proba))
        # Gate evidence that needs the model: directional probes and per-slice AUC/KS (see validation/model_checks.json).
        from validation import fairness as fairness_validation
        from validation import model_checks
        checks = model_checks.run(lambda frame: pipe.predict_proba(frame)[:, 1], X_test, y_np, proba)
        model_checks.log_to_mlflow(mlflow, checks)
        for line in model_checks.failures(checks):
            logger.warning(f"   model check failed: {line}")

        audit_cols = [c for c in ("CODE_GENDER",) if c in df.columns]
        audit_test = df.loc[X_test.index, audit_cols] if audit_cols else None
        fairness_report = fairness_validation.evaluate_fairness(y_np, proba, X_test, audit_df=audit_test)
        protected_defs = [
            name for name in catalog.names()
            if catalog.definition(name).sensitivity == "protected" and name not in features
        ]
        model_card_md = fairness_validation.render_model_card(
            model_name=args.register_name,
            model_type=MODEL_TYPE,
            feature_set_version=feature_set.version,
            feature_set_sha256=feature_set.digest,
            n_features=len(features),
            protected_excluded=protected_defs,
            dataset_digest=lineage["dataset"]["digest"],
            train_rows=len(X_train),
            holdout_rows=len(X_test),
            metrics_summary={"auc": float(auc), "aucpr": float(aucpr), "brier": float(brier), "ece": float(ece)},
            fairness_report=fairness_report,
            git_commit=lineage["code"]["git_commit"],
        )
        threshold_policy_md = fairness_validation.render_threshold_policy(y_np, proba, eval_threshold=THRESHOLD)
        fairness_validation.log_to_mlflow(mlflow, fairness_report, model_card_md, threshold_policy_md)

        model_options = {}
        if hasattr(mlflow.sklearn, "SERIALIZATION_FORMAT_SKOPS"):
            # MLflow 3 uses skops by default. Allow the custom types used by this pipeline.
            model_options["skops_trusted_types"] = [
                f"{type(pre).__module__}.{type(pre).__qualname__}",
                f"{type(clf).__module__}.{type(clf).__qualname__}",
                "xgboost.core.Booster",
                "sklearn.calibration._CalibratedClassifier",
            ]
        model_info = mlflow.sklearn.log_model(
            sk_model=pipe,
            artifact_path="model",
            signature=registration_signature(X_train, cat_cols),
            registered_model_name=args.register_name,
            **model_options,
        )
        logger.info(f"   Run ID: {run.info.run_id}")
        logger.info(f"   Tracking URI: {mlflow.get_tracking_uri()}")
        logger.info(f"   Artifact URI: {run.info.artifact_uri}")
        logger.info(f"   Logged model URI: {getattr(model_info, 'model_uri', 'n/a')}\n")

        mlflow.log_dict(feature_set.manifest(), "model/feature_set.json")

        # Generate feast_metadata.yaml — consumed by the scoring service at startup to:
        #   1. Validate that all required features are present in the Feast registry
        #   2. Build the feature_refs list for online store lookup
        #   3. Map Feast feature names (lowercase) -> model column names (uppercase)
        # This artifact is the contract between training and serving; without it the
        # scoring service raises RuntimeError on startup.
        feast_metadata = {
            "feature_set_version": feature_set.version,
            "feature_set_sha256": feature_set.digest,
            "feature_set_status": set_status,
            "selected_features": features,
            "num_features": len(features),
            "cat_features": cat_cols,
            "num_features_list": num_cols,
            "threshold": THRESHOLD,
            "training_date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "model_signature": {
                "inputs": features,  # uppercase column names expected by the sklearn pipeline
            },
            # feature_mapping and feast_feature_refs are resolved dynamically at serving
            # startup by querying the live Feast registry — no hardcoding needed here.
            "feature_mapping": {f.lower(): f for f in features},
        }
        import yaml
        serving_ready = False
        with tempfile.TemporaryDirectory() as workdir:
            feast_metadata_path = Path(workdir) / "feast_metadata.yaml"
            with open(feast_metadata_path, "w") as f:
                yaml.dump(feast_metadata, f, default_flow_style=False, sort_keys=False)
            if isinstance(pipe, Pipeline) and isinstance(pipe.named_steps["clf"], XGBClassifier):
                # The bundle (booster, frozen preprocessing, reason map, feast_metadata, golden rows) is
                # what Triton and the scoring service load. Exporting also proves it reproduces `pipe`.
                bundle = Path(workdir) / "serving"
                manifest = export_serving_artifacts(
                    pipe, X_test, bundle,
                    feature_set_sha256=feature_set.digest,
                    feast_metadata_path=feast_metadata_path,
                    reference_frame=X_train,
                )
                mlflow.log_artifacts(str(bundle), artifact_path="serving")
                serving_ready = True
                logger.info(f"   Logged serving bundle ({manifest['n_features']} features, "
                            f"{manifest['golden_rows']} golden rows)\n")
            else:
                logger.warning(
                    "Evaluation-only registration: only Pipeline(pre, XGBClassifier) can export a serving bundle "
                    "(calibrated and CatBoost models would not match a raw booster).\n"
                )
                mlflow.log_artifact(str(feast_metadata_path), artifact_path="serving")

        # Log the config JSON for full reproducibility traceability
        if args.config and Path(args.config).exists():
            mlflow.log_artifact(args.config, artifact_path="model")
            logger.info(f"   Logged config artifact: {args.config}\n")

        client = mlflow.tracking.MlflowClient()
        version = next(
            (v.version for v in client.search_model_versions(f"name='{args.register_name}'")
             if v.run_id == run.info.run_id),
            None,
        )
        if version is None:
            if args.alias:
                logger.warning("Could not resolve model version for this run; alias not set")
        else:
            version_tags = {
                "dataset_digest": lineage["dataset"]["digest"],
                "git_commit": lineage["code"]["git_commit"],
                "feature_set_sha256": feature_set.digest,
                "dbt_run_id": lineage["transform"]["dbt_run_id"] or "unknown",
                "data_cutoff": lineage["dataset"]["system_cutoff"] or "unknown",
                model_checks.TAG: "passed" if checks["passed"] else "failed",
                **fairness_validation.tags_for_version(fairness_report),
            }
            for tag, value in version_tags.items():
                client.set_model_version_tag(args.register_name, str(version), tag, str(value))
            if args.alias and serving_ready:
                client.set_registered_model_alias(args.register_name, args.alias, str(version))
                logger.info(f"   Alias '{args.alias}' -> version {version}\n")

    if args.alias and (not serving_ready or version is None):
        logger.error("Requested serving alias '{}' was not assigned", args.alias)
        return 1
    logger.info(f"Run complete. AUC={auc:.4f}, Accuracy@0.3={acc:.4f}. Registered under '{args.register_name}'.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
