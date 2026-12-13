# Kubeflow Pipelines - Training Prototype

This prototype pipeline snapshots training data from MinIO, tunes hyperparameters, and registers the best model to MLflow. Treat `services/model-lifecycle/training/train_register.py` as the validated local training and MLflow registration path unless you have a verified KFP run artifact.

Components
- fetch_minio_snapshot: downloads a CSV from MinIO/S3 to the pipeline workspace (auditable snapshot).
- split_training_snapshot: splits the snapshot into the tuning set and a holdout that tuning never sees, and records both identities in the lineage.
- ray_tune_hyperparams: distributed/parallel hyperparameter tuning using Ray Tune (connect to an external Ray cluster or run locally in‑pod).
- train_and_register: trains with best params and registers/logs to MLflow; logs the serving bundle under serving/ and optionally sets the champion or challenger alias.

Notes
- This is a quick-iteration skeleton; swap `ray_tune_hyperparams` with Katib or a validated production pipeline before making production training claims.
- All credentials are provided as parameters/envs; do not hardcode secrets.

Quick Start
1) Install the pinned compiler (`pip install -r services/model-lifecycle/pipeline/requirements.txt`), build both recipe images from the repository root, then compile the pipeline.

   ```bash
   docker build -f services/model-lifecycle/pipeline/Dockerfile -t credit-risk-kfp-trainer:dev .
   docker build -f services/model-lifecycle/pipeline/Dockerfile \
     --build-arg BASE_IMAGE=python:3.9-slim -t credit-risk-kfp-ray:dev .
   python services/model-lifecycle/pipeline/compile_pipeline.py
   ```

   The compiler writes `training_pipeline.yaml`. Load both images into the trial cluster or
   compile with `CRQ_KFP_TRAINER_IMAGE` and `CRQ_KFP_RAY_IMAGE` set to pullable, versioned
   image references. Both images must contain the recipe from the same source revision.
   The pipeline expects the same 24 input columns as the local CLI plus `TARGET`.
   Extra snapshot columns, including `SK_ID_CURR`, are excluded from model inputs.
   Set `feature_set_version` in `config_json` to choose another packaged set.
   Use the same catalog revision in both images. Registration checks the digest
   returned by tuning and logs the resolved feature set with the MLflow run.


2) (Optional) Deploy Ray for distributed tuning
   - Install KubeRay operator (Helm) and apply the cluster manifest:
     helm repo add kuberay https://ray-project.github.io/kuberay-helm && helm repo update
     helm install kuberay-operator kuberay/kuberay-operator -n ray-system --create-namespace
     kubectl apply -f platform/ml/kuberay-operator/raycluster.yaml

3) Submit the compiled pipeline to the Kubeflow Pipelines endpoint of your target (for the lab, the one deployed by `make k8s-kubeflow-lab`) and supply the snapshot, registry and trial run parameters:
   - s3_endpoint: http://minio.minio.svc.cluster.local:9000 (example)
   - bucket: your-bucket
   - object_key: path/to/your.csv
   - mlflow_tracking_uri: http://mlflow.ml.svc.cluster.local:80 (example)
   - mlflow_s3_endpoint_url: http://minio.minio.svc.cluster.local:9000
   - aws_access_key_id / aws_secret_access_key: optional manual-run credentials; automated retraining leaves these blank
   - experiment: credit-risk
   - register_name: credit_risk_model
   - alias: leave empty during validation so the candidate stays unpromoted
   - ray_address: leave empty for the first trial. For remote Ray, every worker must use
     the recipe module, the same dependency versions as the tuning task, and access to the snapshot path.
   - ray_num_samples: 12 (number of HPO trials)
   - ray_cpus_per_trial: 1.0
   - ray_gpus_per_trial: 0.0

Security
- Automated runs attach `training-s3-credentials` to the `fetch_minio_snapshot` and
  `train_and_register` component pods as `AWS_ACCESS_KEY_ID` and
  `AWS_SECRET_ACCESS_KEY`. Create it in the namespace where KFP launches component
  pods, scoped to training snapshot reads and the MLflow artifact store. Manual runs
  may still use explicit credential parameters. Never pass credentials through
  automated Airflow configuration or KFP run parameters.
- If your cluster blocks egress, pre-bake images with required packages.

The drift evaluator rejects a published `application_train` object unless it
contains the configured feature set and `TARGET`. The warehouse's raw Home
Credit `application_train` source does not contain the derived bureau, POS, and
previous-application features required by the current model. A gold, labeled
training export from the validated mart is still required before the automated
evaluator can submit a candidate run; raw snapshots remain fail-closed.

Future
- Optionally integrate Katib, or connect to a KubeRay-managed RayCluster for multi-pod tuning.
- Add data versioning tags from MinIO object ETag/last-modified to MLflow run params.
