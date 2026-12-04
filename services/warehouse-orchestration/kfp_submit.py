"""Submit one KFP candidate run from a JSON request on stdin."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys

def _training_lineage(client, run_id: str) -> dict:
    """Checksum of the file the version was trained on and when it was trained; None where the run does not record them."""
    digest = None
    try:
        with open(client.download_artifacts(run_id, "lineage.json"), encoding="utf-8") as stream:
            digest = (json.load(stream).get("dataset") or {}).get("source_file_sha256")
    except Exception:  # a version without lineage is reported as unknown, never guessed
        digest = None
    started = client.get_run(run_id).info.start_time  # milliseconds since the epoch
    from datetime import datetime, timezone
    trained = datetime.fromtimestamp(started / 1000, tz=timezone.utc).isoformat() if started else None
    return {"source_file_sha256": digest, "trained_at_utc": trained}


def _inspect_model(request: dict) -> dict:
    """Resolve feature metadata from the exact registered model version."""
    import mlflow
    import yaml
    from mlflow.tracking import MlflowClient

    model_name = request["model_name"]
    model_version = str(request["model_version"])
    client = MlflowClient(tracking_uri=os.environ["MLFLOW_TRACKING_URI"])
    version = client.get_model_version(model_name, model_version)
    if str(version.version) != model_version or not version.run_id:
        raise ValueError("MLflow returned a different or incomplete model version")
    for artifact in ("serving/feast_metadata.yaml", "feast_metadata.yaml"):
        try:
            local = client.download_artifacts(version.run_id, artifact)
            with open(local, encoding="utf-8") as stream:
                contract = yaml.safe_load(stream)
                feature_file = client.download_artifacts(version.run_id, "model/feature_set.json")
                with open(feature_file, encoding="utf-8") as feature_stream:
                    feature_manifest = json.load(feature_stream)
                return {"model_name": model_name, "model_version": model_version,
                        "run_id": version.run_id, "contract": contract,
                        "feature_manifest": feature_manifest,
                        "champion_training": _training_lineage(client, version.run_id)}
        except (OSError, mlflow.exceptions.MlflowException):
            continue
    raise ValueError("registered model version has no feast_metadata.yaml feature contract")


def main() -> int:
    request = json.load(sys.stdin)
    if request.get("action") == "inspect_model":
        # The model registry's object store has its own keys; the DAG's own AWS_* belong to the snapshot store.
        if os.getenv("REGISTRY_AWS_ACCESS_KEY_ID") and os.getenv("REGISTRY_AWS_SECRET_ACCESS_KEY"):
            os.environ["AWS_ACCESS_KEY_ID"] = os.environ["REGISTRY_AWS_ACCESS_KEY_ID"]
            os.environ["AWS_SECRET_ACCESS_KEY"] = os.environ["REGISTRY_AWS_SECRET_ACCESS_KEY"]
        print(json.dumps(_inspect_model(request), sort_keys=True))
        return 0
    from kfp import Client

    endpoint = os.environ["KFP_ENDPOINT"]
    namespace = os.getenv("KFP_NAMESPACE", "kubeflow")
    client = Client(host=endpoint, namespace=namespace)
    experiment_name = os.getenv("KFP_EXPERIMENT", "credit-risk-retraining")
    experiment = None
    page_token = ""
    while True:
        experiments = client.list_experiments(page_size=100, page_token=page_token, namespace=namespace)
        experiment = next((item for item in (experiments.experiments or []) if item.display_name == experiment_name), None)
        if experiment is not None:
            break
        page_token = experiments.next_page_token or ""
        if not page_token:
            break
    if experiment is None:
        experiment = client.create_experiment(name=experiment_name, namespace=namespace)
    experiment_id = experiment.experiment_id
    run_name = request["run_name"]
    page_token = ""
    while True:
        result = client.list_runs(
            experiment_id=experiment_id,
            page_size=100,
            page_token=page_token,
            namespace=namespace,
        )
        existing = next((run for run in (result.runs or []) if run.display_name == run_name), None)
        if existing is not None:
            print(json.dumps({"run_id": existing.run_id, "run_name": run_name, "created": False}))
            return 0
        page_token = result.next_page_token or ""
        if not page_token:
            break

    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        run = client.create_run_from_pipeline_package(
            pipeline_file=os.environ.get("KFP_TRAINING_PIPELINE_FILE", "/opt/airflow/dags/training_pipeline.yaml"),
            arguments=request["params"],
            run_name=run_name,
            experiment_id=experiment_id,
            namespace=namespace,
            enable_caching=False,
        )
    print(json.dumps({"run_id": run.run_id, "run_name": run_name, "created": True}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
