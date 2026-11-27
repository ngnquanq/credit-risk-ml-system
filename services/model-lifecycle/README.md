# model-lifecycle

Everything between a feature set and a model that serves traffic: train, register, validate, promote, serve.

| Part | Folder | What it does |
|---|---|---|
| Training | `training/` | Preprocessing, training, registration to MLflow. `model_pipeline.py` tunes and picks a model; `train_register.py` registers it |
| KFP pipeline | `pipeline/` | The same training as a Kubeflow pipeline, with its image |
| Validation | `validation/` | Holdout metrics, `validation.json`, the champion gate (human tag plus AUC and calibration), bins and PSI |
| Promoter | `promoter/` | Stateless reconciler: MLflow aliases to the Triton model repository on MinIO, parity gate, then the `scoring-routing` ConfigMap |
| Monitoring | `monitoring/` | Daily CronJob: score PSI, input CSI, shadow against champion, decision mix |

The model is data, not an image. See [ADR-0018](../../docs/adr/0018-serve-the-model-with-triton.md) and [model serving](../../docs/architecture/model-serving.md). Triton lives in `platform/ml/k8s/triton/` and scoring in `services/scoring/`.

- Uses: `contracts/feature_catalog` (feature sets). Does not import other services (`lint-imports`)
- Test: `pytest tests/unit/training` (also the promoter, validation and monitoring tests)
- Run: `python services/model-lifecycle/training/model_pipeline.py`, then `python services/model-lifecycle/training/train_register.py --config best_model_config.json`
- In the cluster: `make k8s-kubeflow`, `make k8s-model-registry`, `make k8s-model-serving`, `make k8s-model-buckets`, `make k8s-triton`, `make k8s-promoter`, `make k8s-scoring`, `make k8s-monitoring`
