# Model lifecycle

| Part | Folder | Support and deployment |
|---|---|---|
| Local training | [training](training/) | Validated CLI for tuning, training and registration in MLflow. |
| KFP training | [pipeline](pipeline/README.md) | Prototype snapshot, Ray Tune and registration flow. Use a verified run artifact before relying on its output. |
| Validation | [validation](validation/) | Holdout metrics, fairness evidence, score bins and approval gates. |
| Promoter | [promoter](promoter/) | Reconciles MLflow aliases with Triton and publishes `scoring-routing` after parity passes. |
| Model monitoring | [monitoring](monitoring/) | Daily PSI, CSI, shadow comparison and decision mix. Deploy with `make k8s-model-monitoring`. |
| Reporting publication | [reporting-publish](reporting-publish/) | Daily publication of model versions, thresholds, score bins and gains to ClickHouse. Deploy with `make reporting-publish-deploy`. |

## Local training and registration

Start the MLflow tracking server, registry and artifact storage first. On the lab, deploy with `make k8s-model-registry` and connect through `make pf-mlflow`. Set `MLFLOW_TRACKING_URI` for that server and configure artifact-store access if required by the server setup.

From the repository root, use a labeled CSV containing the packaged feature columns and `TARGET`. Both examples use the validated local dataset produced by the [root training workflow](../../README.md).

```bash
python services/model-lifecycle/training/model_pipeline.py \
  --data data/complete_feature_dataset.csv \
  --config-out data/best_model_config.json

python services/model-lifecycle/training/train_register.py \
  --data data/complete_feature_dataset.csv \
  --config data/best_model_config.json \
  --experiment credit-risk --register-name credit_risk_model
```

Check that the tuner wrote the config. In MLflow, confirm the new model version points to the successful run and that the run contains validation evidence and the `serving/manifest.json` artifact. Leave the candidate unaliased pending review.

The KFP trial path additionally requires the labeled training snapshot, access to MinIO and MLflow, and the pipeline images and compiled package. Use `make k8s-kubeflow-lab` for the standalone lab API after the internal CA is ready. Follow the [prototype instructions](pipeline/README.md) for its optional Ray workload and run inputs. Use the lab API for submissions because the standalone install has no UI.

## First route

Complete the [lab serving stages](../../docs/03-handoff/test-env-runbook.md#serving-and-first-decision), including the serving images, storage and bundle access, Feast, Knative, Triton and promoter. With an approved version, use the [MLflow champion procedure](../../docs/architecture/model-serving.md#operator-runbook). Confirm the promoter writes the route, the exact Triton version is ready, and the same champion is loaded by scoring and recorded for a new smoke application. [Serving checks](../../docs/runbooks/scoring-down.md#verify-serving-and-the-recorded-outcome)

## Daily monitoring and reporting

After first routing, verify Kafka and ClickHouse are available, including the application mart. Model monitoring needs read-only ClickHouse access, read access to serving bundles, and a training MinIO report bucket and writer. The reporting publication job needs access to MLflow, the champion's holdout artifact (or its original training CSV), and schema and writer setup in ClickHouse. Follow the [lab report storage setup](../../docs/03-handoff/lab-bi-recovery.md).

```bash
make build-model-monitoring build-reporting-publish
make k8s-monitoring-clickhouse-user
make k8s-model-monitoring
make reporting-publish-deploy
```

After the first successful serving run, check the scheduled Jobs or create a one-off monitoring Job and run the reporting target:

```bash
kubectl -n kserve create job model-monitoring-first --from=cronjob/model-monitoring
kubectl -n kserve wait --for=condition=complete job/model-monitoring-first --timeout=600s
kubectl -n kserve logs job/model-monitoring-first
make reporting-publish-run
```

For monitoring, confirm the log reports the routed model version and the report URI, and check that the report exists in training MinIO. For reporting, verify the run has no failed parts and that ClickHouse has the expected records for the active champion. Check the Job's Complete condition as well as its logs.
