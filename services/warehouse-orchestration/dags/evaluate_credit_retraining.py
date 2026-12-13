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
    confirmed_drift_report_pair,
    evidence_revision,
    retraining_circuit_breaker,
    retraining_evidence_revision,
    validate_feature_contract,
    validate_retraining_config,
    validate_drift_signal,
    verify_published_manifest,
    verify_labeled_csv,
)
from snapshot_publication import immutable_manifest_key
from warehouse_refresh import matches_warehouse_publication


def _required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise AirflowFailException(f"required configuration {name} is missing")
    return value


def _record_retraining_audit(event: dict) -> None:
    """Append a retraining audit event to ops-db (table provisioned by ops-db migrations).

    Uses OPS_DB_* settings shared by operational services. The relation is
    append-only and keyed by event_id to make Airflow task retries idempotent.
    """
    required = ("OPS_DB_HOST", "OPS_DB_USER", "OPS_DB_PASSWORD")
    missing = [name for name in required if not os.getenv(name)]
    if missing:
        raise AirflowFailException(f"retraining audit configuration missing: {', '.join(missing)}")
    event_id = event.get("event_id")
    if not isinstance(event_id, str) or not re.fullmatch(r"[0-9a-f]{64}", event_id):
        raise AirflowFailException("retraining audit event has no valid event_id")
    try:
        import psycopg2

        with psycopg2.connect(
            host=os.environ["OPS_DB_HOST"], port=os.getenv("OPS_DB_PORT", "5432"),
            dbname=os.getenv("OPS_DB_NAME", "operations"), user=os.environ["OPS_DB_USER"],
            password=os.environ["OPS_DB_PASSWORD"], sslmode=os.getenv("OPS_DB_SSLMODE", "prefer"),
            connect_timeout=int(os.getenv("OPS_DB_CONNECT_TIMEOUT", "5")),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO retraining_audit_event (event_id, occurred_at, event_type, model_version, "
                    "evidence_revision, details) VALUES (%s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (event_id) DO NOTHING",
                    (event_id, event["occurred_at"], event["event_type"], event["model_version"],
                     event["evidence_revision"], json.dumps(event.get("details", {}), sort_keys=True)),
                )
    except Exception as exc:
        raise AirflowFailException("could not persist retraining audit event to ops-db") from exc


def _submission_lock(run_name: str):
    """Hold a Postgres advisory lock named by the run while it is looked up and created in KFP.

    The helper's look-up-then-create is not atomic: two executions of the same task (a retry racing a slow attempt) could
    both create a run. The second execution waits here, then finds the first one's run and reuses it.
    """
    import contextlib

    @contextlib.contextmanager
    def _held():
        if not all(os.getenv(name) for name in ("OPS_DB_HOST", "OPS_DB_USER", "OPS_DB_PASSWORD")):
            raise AirflowFailException("retraining submission lock configuration missing (OPS_DB_*)")
        import psycopg2

        connection = psycopg2.connect(
            host=os.environ["OPS_DB_HOST"], port=os.getenv("OPS_DB_PORT", "5432"),
            dbname=os.getenv("OPS_DB_NAME", "operations"), user=os.environ["OPS_DB_USER"],
            password=os.environ["OPS_DB_PASSWORD"], sslmode=os.getenv("OPS_DB_SSLMODE", "prefer"),
            connect_timeout=int(os.getenv("OPS_DB_CONNECT_TIMEOUT", "5")))
        try:
            connection.autocommit = True
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_lock(hashtext(%s))", (f"retraining-submit:{run_name}",))
            yield
        finally:
            connection.close()  # closing the session releases the lock

    return _held()


def _audit_event(event_type: str, model_version: str, revision: str, details: dict) -> dict:
    canonical = json.dumps(
        {"event_type": event_type, "model_version": model_version,
         "evidence_revision": revision, "details": details},
        sort_keys=True, separators=(",", ":"),
    )
    return {
        "event_id": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "event_type": event_type,
        "model_version": model_version,
        "evidence_revision": revision,
        "details": details,
    }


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
            pair = confirmed_drift_report_pair(reports, model_version=model_version, now=datetime.now(timezone.utc))
            windows = [{"start": start.isoformat(), "end": end.isoformat(), "psi": psi}
                       for start, end, psi in pair]
            revision = evidence_revision(reports, model_version=model_version)
            _record_retraining_audit(_audit_event(
                "drift_evidence_accepted", model_version, revision,
                {"windows": windows},
            ))
            return {"model_version": model_version,
                    "evidence_revision": revision,
                    "windows": windows}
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
            return {**resolved, "windows": drift["windows"], "evidence_revision": drift["evidence_revision"]}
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
        _record_retraining_audit(_audit_event(
            "policy_review_package_created", version, drift["evidence_revision"],
            {"package_id": package["package_id"], "package_sha256": package["package_sha256"], "object_key": key},
        ))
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
        try:
            manifest_key = immutable_manifest_key(pointer, prefix)
        except ValueError as exc:
            raise AirflowFailException("published pointer references an invalid immutable manifest key") from exc
        manifest_body = client.get_object(Bucket=bucket, Key=manifest_key)["Body"].read()
        snapshot, manifest = verify_published_manifest(
            pointer, manifest_body, prefix=prefix,
            verify_legacy=lambda raw: matches_warehouse_publication(pointer, raw),
        )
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
            "evidence_revision": retraining_evidence_revision(model["model_version"], model["windows"], table["sha256"]),
            "drift_evidence_revision": model["evidence_revision"],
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
        _record_retraining_audit(_audit_event(
            "retraining_gate_evaluated", snapshot["model_version"], snapshot["evidence_revision"],
            {"snapshot_id": snapshot["snapshot_id"], "snapshot_sha256": snapshot["snapshot_sha256"],
             "drift_evidence_revision": snapshot["drift_evidence_revision"],
             "allowed": decision["allowed"], "reasons": decision["reasons"]},
        ))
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
                "evidence_revision": snapshot["evidence_revision"],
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
            _record_retraining_audit(_audit_event(
                "candidate_dry_run_built", snapshot["model_version"], snapshot["evidence_revision"],
                {"run_name": run_name, "snapshot_id": snapshot["snapshot_id"]},
            ))
            return f"dry-run:{run_name}"
        _required("KFP_ENDPOINT")
        helper = os.getenv("KFP_SUBMIT_HELPER", "/opt/airflow/dags/kfp_submit.py")
        python = os.getenv("KFP_CLIENT_PYTHON", "/opt/kfp-venv/bin/python")
        with _submission_lock(run_name):
            result = subprocess.run(
                # Reviewed: argv is operator deploy config (KFP helper), not request data; no shell.
                [python, helper],  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args
                input=json.dumps({"run_name": run_name, "params": params}),
                text=True,
                capture_output=True,
                check=False,
            )
        if result.returncode != 0:
            tail = (result.stderr or "").strip().splitlines()[-1:] or [""]
            raise AirflowFailException(f"KFP candidate submission failed (exit {result.returncode}): {tail[0][:200]}")
        try:
            run_id = json.loads(result.stdout.strip().splitlines()[-1])["run_id"]
            _record_retraining_audit(_audit_event(
                "candidate_submitted", snapshot["model_version"], snapshot["evidence_revision"],
                {"run_id": run_id, "run_name": run_name, "snapshot_id": snapshot["snapshot_id"]},
            ))
            return run_id
        except (IndexError, KeyError, json.JSONDecodeError) as exc:
            raise AirflowFailException("KFP candidate submission returned an invalid response") from exc

    drift = verify_alert_and_drift()
    package = policy_review_package(drift)
    model = resolve_model_contract(drift)
    package >> model
    snapshot = validate_published_snapshot(model)
    start_candidate(retraining_gate(snapshot))


evaluate_credit_retraining()
