"""Alert-triggered retraining gate; a successful run only registers a candidate."""

from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime, timezone
import hashlib

import boto3
from airflow.decorators import dag, task
from airflow.exceptions import AirflowFailException, AirflowSkipException
from airflow.operators.python import get_current_context

from retraining_logic import (
    build_policy_review_package,
    candidate_run_name,
    confirmed_drift_reports,
    retraining_circuit_breaker,
    validate_feature_contract,
    validate_retraining_config,
    validate_drift_signal,
    verify_published_manifest,
    verify_labeled_csv,
)


def _required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise AirflowFailException(f"required configuration {name} is missing")
    return value


@dag(
    dag_id="evaluate_credit_retraining",
    schedule=None,
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    catchup=False,
    max_active_runs=1,
    tags=["credit-risk", "model-lifecycle", "candidate-only"],
    doc_md=(
        "Triggered by a `CreditRiskScoreDrift` Alertmanager payload. Requires two fresh, non-overlapping monitoring "
        "reports with healthy inputs for one model version. Sustained drift sends a policy review package (strategy "
        "curve and recommendation) for the model owner and credit risk manager; it never retrains by itself. A "
        "candidate run starts only past the retraining circuit breaker: a published labelled snapshot with new "
        "outcome labels, newer than the champion's training data."
    ),
)
def evaluate_credit_retraining():
    @task
    def verify_alert_and_drift() -> dict:
        try:
            conf = get_current_context()["dag_run"].conf or {}
            model_version = validate_drift_signal(conf)
            bucket = os.getenv("MODEL_MONITORING_REPORT_BUCKET") or _required("TRAINING_SNAPSHOT_BUCKET")
            prefix = os.getenv("MODEL_MONITORING_REPORT_PREFIX", "model-monitoring/reports").strip("/")
            endpoint = os.getenv("MODEL_MONITORING_REPORT_S3_ENDPOINT") or _required("TRAINING_SNAPSHOT_S3_ENDPOINT")
            client = boto3.client("s3", endpoint_url=endpoint)
            version_hash = hashlib.sha256(model_version.encode("utf-8")).hexdigest()[:24]
            report_prefix = f"{prefix}/{version_hash}/" if prefix else f"{version_hash}/"
            reports = []
            paginator = client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=bucket, Prefix=report_prefix):
                for obj in page.get("Contents", []):
                    if not obj["Key"].endswith(".json"):
                        continue
                    reports.append(json.loads(client.get_object(Bucket=bucket, Key=obj["Key"])["Body"].read()))
            windows = confirmed_drift_reports(reports, model_version=model_version, now=datetime.now(timezone.utc))
            return {"model_version": model_version,
                    "windows": [{"end": end.isoformat(), "psi": psi} for end, psi in windows]}
        except (ValueError, KeyError, TypeError) as exc:
            raise AirflowFailException(f"retraining signal rejected: {exc}") from exc

    @task
    def resolve_model_contract(drift: dict) -> dict:
        """Read the feature contract attached to this exact MLflow model version."""
        model_version = drift["model_version"]
        model_name = os.getenv("MLFLOW_REGISTERED_MODEL", "credit_risk_model")
        request = {"action": "inspect_model", "model_name": model_name, "model_version": model_version}
        helper = os.getenv("KFP_SUBMIT_HELPER", "/opt/airflow/dags/kfp_submit.py")
        python = os.getenv("KFP_CLIENT_PYTHON", "/opt/kfp-venv/bin/python")
        # Reviewed: argv is operator deploy config (KFP helper), not request data; no shell.
        result = subprocess.run([python, helper], input=json.dumps(request), text=True,  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args
                                capture_output=True, check=False)
        if result.returncode != 0:
            raise AirflowFailException("could not resolve feature contract for alerted MLflow model version")
        try:
            resolved = json.loads(result.stdout.strip().splitlines()[-1])
            resolved["contract"] = validate_feature_contract(resolved["contract"], resolved["feature_manifest"])
            return resolved
        except (IndexError, KeyError, json.JSONDecodeError, ValueError) as exc:
            raise AirflowFailException(f"registered model feature contract rejected: {exc}") from exc

    @task
    def policy_review_package(drift: dict) -> str:
        """Sustained drift: attach the strategy evidence for the model owner and the credit risk manager."""
        from warehouse_refresh import ClickHouseHTTP

        version = drift["model_version"]
        client = ClickHouseHTTP()

        def rows(table: str) -> list[dict]:
            out = client.execute(
                f"SELECT * FROM model_monitoring.{table} WHERE model_version = '{version}' "
                f"AND generated_at = (SELECT max(generated_at) FROM model_monitoring.{table} "
                f"WHERE model_version = '{version}') FORMAT JSONEachRow")
            return [json.loads(line) for line in out.splitlines() if line.strip()]

        try:
            package = build_policy_review_package(
                version, [(datetime.fromisoformat(w["end"]), w["psi"]) for w in drift["windows"]],
                rows("policy_strategy_curve"), rows("policy_recommendation"), now=datetime.now(timezone.utc))
        except ValueError as exc:
            raise AirflowFailException(f"policy review package rejected: {exc}") from exc
        bucket = os.getenv("MODEL_MONITORING_REPORT_BUCKET") or _required("TRAINING_SNAPSHOT_BUCKET")
        endpoint = os.getenv("MODEL_MONITORING_REPORT_S3_ENDPOINT") or _required("TRAINING_SNAPSHOT_S3_ENDPOINT")
        key = f"model-monitoring/policy-review/{package['package_id']}.json"
        boto3.client("s3", endpoint_url=endpoint).put_object(
            Bucket=bucket, Key=key, Body=json.dumps(package, sort_keys=True, default=str).encode(),
            ContentType="application/json")
        print(json.dumps({"event": "policy_review_package", "model_version": version, "key": key,
                          "package_sha256": package["package_sha256"], "notify": package["notify"],
                          "policy_change": "none"}, sort_keys=True))
        return key

    @task
    def validate_published_snapshot(model: dict) -> dict:
        """Read only the atomically published pointer and fail closed on any DQ issue."""
        bucket = _required("TRAINING_SNAPSHOT_BUCKET")
        prefix = _required("TRAINING_SNAPSHOT_PREFIX").strip("/")
        endpoint = os.getenv("TRAINING_SNAPSHOT_S3_ENDPOINT")
        client = boto3.client("s3", endpoint_url=endpoint)
        root = f"{prefix}/" if prefix else ""
        pointer_key = f"{root}published/latest.json"
        pointer_body = client.get_object(Bucket=bucket, Key=pointer_key)["Body"].read()
        pointer = json.loads(pointer_body)
        manifest_key = pointer.get("manifest_key")
        snapshot_id = pointer.get("snapshot_id")
        if (
            not isinstance(snapshot_id, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", snapshot_id)
            or manifest_key != f"{root}{snapshot_id}/manifest.json"
        ):
            raise AirflowFailException("published pointer references an invalid immutable manifest key")
        manifest_body = client.get_object(Bucket=bucket, Key=manifest_key)["Body"].read()
        snapshot, manifest = verify_published_manifest(pointer, manifest_body, prefix=prefix)
        table = manifest["tables"]["application_train"]
        object_key = table["key"]
        snapshot_root = f"{root}{snapshot['snapshot_id']}/"
        if not object_key.startswith(snapshot_root) or ".." in object_key.split("/"):
            raise AirflowFailException("application_train object is outside its immutable snapshot prefix")
        body = client.get_object(Bucket=bucket, Key=object_key)["Body"].read()
        contract = model["contract"]
        quality = verify_labeled_csv(body, table, required_features=contract["features"])
        return {
            "bucket": bucket,
            "object_key": object_key,
            "snapshot_id": snapshot["snapshot_id"],
            "snapshot_sha256": table["sha256"],
            "model_version": model["model_version"],
            "model_name": model["model_name"],
            "model_run_id": model["run_id"],
            "created_at_utc": snapshot["created_at_utc"],
            "new_labels": manifest.get("new_labels"),
            "champion_training": model.get("champion_training") or {},
            "feature_set_version": contract["feature_set_version"],
            "feature_set_sha256": contract["feature_set_sha256"],
            "rows": quality["rows"],
            "positive_rows": quality["positive_rows"],
        }

    @task
    def retraining_gate(snapshot: dict) -> dict:
        """Circuit breaker: no supervised retraining without new outcome labels. A block skips the run and says why."""
        decision = retraining_circuit_breaker(
            {"snapshot_id": snapshot["snapshot_id"], "sha256": snapshot["snapshot_sha256"],
             "created_at_utc": snapshot["created_at_utc"], "new_labels": snapshot["new_labels"]},
            snapshot["champion_training"])
        print(json.dumps({"event": "retraining_gate", **decision}, sort_keys=True))
        if not decision["allowed"]:
            raise AirflowSkipException("retraining blocked: " + "; ".join(decision["reasons"]))
        return snapshot

    @task
    def start_candidate(snapshot: dict) -> str:
        """Submit at most one deterministic KFP run; empty alias prevents promotion."""
        try:
            config = json.loads(os.getenv("RETRAIN_CONFIG_JSON", "{}"))
            if not isinstance(config, dict):
                raise ValueError("RETRAIN_CONFIG_JSON must be a JSON object")
            config = validate_retraining_config(config, snapshot)
            config["retraining_source"] = {
                "model_name": snapshot["model_name"], "model_version": snapshot["model_version"],
                "model_run_id": snapshot["model_run_id"], "snapshot_id": snapshot["snapshot_id"],
                "snapshot_sha256": snapshot["snapshot_sha256"],
            }
        except (json.JSONDecodeError, ValueError) as exc:
            raise AirflowFailException(f"retraining config rejected: {exc}") from exc
        dry_run = os.getenv("KFP_DRY_RUN", "false").lower() in {"1", "true", "yes"}
        s3_endpoint = os.getenv("TRAINING_SNAPSHOT_S3_ENDPOINT", "")
        tracking_uri = os.getenv("MLFLOW_TRACKING_URI", "")
        artifact_endpoint = os.getenv("MLFLOW_S3_ENDPOINT_URL", "")
        if not dry_run:
            s3_endpoint = _required("TRAINING_SNAPSHOT_S3_ENDPOINT")
            tracking_uri = _required("MLFLOW_TRACKING_URI")
            artifact_endpoint = _required("MLFLOW_S3_ENDPOINT_URL")
        experiment = os.getenv("KFP_EXPERIMENT", "credit-risk-retraining")
        params = {
            "bucket": snapshot["bucket"],
            "object_key": snapshot["object_key"],
            "s3_endpoint": s3_endpoint,
            "mlflow_tracking_uri": tracking_uri,
            "mlflow_s3_endpoint_url": artifact_endpoint,
            # Component pods resolve these from their K8s Secret-injected env;
            # never put credential values in KFP run parameters or metadata.
            "aws_access_key_id": "",
            "aws_secret_access_key": "",
            "experiment": experiment,
            "register_name": snapshot["model_name"],
            "alias": "",
            "config_json": json.dumps(config, sort_keys=True),
            "ray_address": "",
            "ray_num_samples": int(os.getenv("RETRAIN_RAY_NUM_SAMPLES", "1")),
            "ray_cpus_per_trial": 1.0,
            "ray_gpus_per_trial": 0.0,
            "entity_key": "sk_id_curr",
            "n_bootstrap": 1000,
            "ci_level": 0.95,
            "decision_threshold": 0.3,
        }
        run_name = candidate_run_name(params)
        if dry_run:
            return f"dry-run:{run_name}"
        _required("KFP_ENDPOINT")
        helper = os.getenv("KFP_SUBMIT_HELPER", "/opt/airflow/dags/kfp_submit.py")
        python = os.getenv("KFP_CLIENT_PYTHON", "/opt/kfp-venv/bin/python")
        result = subprocess.run(
            # Reviewed: argv is operator deploy config (KFP helper), not request data; no shell.
            [python, helper],  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args
            input=json.dumps({"run_name": run_name, "params": params}),
            text=True,
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            raise AirflowFailException(f"KFP candidate submission failed (exit {result.returncode})")
        try:
            return json.loads(result.stdout.strip().splitlines()[-1])["run_id"]
        except (IndexError, KeyError, json.JSONDecodeError) as exc:
            raise AirflowFailException("KFP candidate submission returned an invalid response") from exc

    drift = verify_alert_and_drift()
    policy_review_package(drift)
    model = resolve_model_contract(drift)
    snapshot = validate_published_snapshot(model)
    start_candidate(retraining_gate(snapshot))


evaluate_credit_retraining()
