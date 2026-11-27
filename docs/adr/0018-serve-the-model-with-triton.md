# ADR-0018: Serve the model with Triton; the model is data, not an image

## Status

Accepted. Supersedes [ADR-0004](0004-kserve-and-bentoml-for-model-serving.md). Partly supersedes [ADR-0009](0009-model-training-and-promotion-pipeline.md): its training and registration steps stay, its packaging and deployment steps are replaced here.

## Date

2026-11-27

## Deciders

Project owner (solution architect).

## Serves

- **Outcomes:** [O6 Model and platform changes ship safely](../01-business/business-outcomes.md#o6-model-and-platform-changes-ship-safely)
- **Epics:** [E6 Fair, governed model](../02-product/epics.md), [E7 Automated, traceable model promotion](../02-product/epics.md#e7-automated-traceable-model-promotion), [E5 Decision delivery](../02-product/epics.md#e5-decision-delivery-and-status-tracking), [E14 Explainability](../02-product/epics.md)
- **Quality attributes:** reliability (rollback, fallback), integrity (no training-serving skew, verified artifacts), security (no privileged builds), operability

## Context

The old flow built a new image for every promotion. The MLflow watcher started a builder Job, the builder produced a BentoML bundle, the serving watcher built a Docker image with privileged Docker-in-Docker, pushed it to a personal Docker Hub, and created one KServe InferenceService per version. Code review of that flow found these defects:

- The builder ConfigMap that actually ran had drifted from `build_and_upload.py`. It shipped no `reason_map.json`, so reason codes were always empty. It shipped no `feature_preprocessing.py`, so unpickling the model could fail.
- Every InferenceService ran the `:latest` tag.
- `reconcile()` iterated a set, so the Sequence could point at an older version.
- Watcher state lived in memory, so a restart rebuilt images.
- Rollback by re-promoting an old version did not work.
- The `champion` alias was set, but nothing read it.
- The builder cloned a hard-coded branch.
- Images were built in a privileged container and pushed to a personal registry.

The lab now has one RTX 3060 GPU. Training and serving also applied preprocessing through two code paths (a pickled sklearn pipeline and a copy in serving), which is a skew risk for a model that decides on people.

## Decision

1. **Training exports a serving bundle per run.** Files: `xgboost.ubj`, `preprocess.json`, `feature_order.json`, `reason_map.json`, `feast_metadata.yaml`, `golden.parquet`, `score_bins.json`, `feature_bins.json`, `manifest.json` (sha256 of every file). The export checks itself against the sklearn pipeline before it leaves training. Training also logs `validation/validation.json`, the `val_*` metrics and the tags `validation.*` to the run. `score_bins.json` (deciles of P(default) on the holdout) and `feature_bins.json` (bins per raw input on the training sample) are the baselines for monitoring.
2. **One preprocessing implementation.** `libs/preprocessing` holds `fit` and `transform`. Training and serving both call it. A golden set (raw rows, expected matrix, probability and margin) is stored in the bundle. At promotion the matrix must be exactly equal, the probability within 1e-5, and the sum of the `treeshap_output` row within 1e-3 of the training margin.
3. **A stateless promoter reconciles MLflow aliases to a Triton model repository on MinIO.** It polls every 15 s. Version folders are write-once and verified by sha256. Loading is explicit. The routing ConfigMap is written last, only after every version it names is loaded and the parity gate passed. Versions already routed with the same manifest skip the gate. A rejected target is not retried for 60 s. One `config.pbtxt` serves one input width, so a version with a different `n_features` is rejected. A challenger that fails is skipped and never blocks a champion switch or a rollback. Audit events: `model.promotion` and `model.promotion_rejected`.
4. **A credit-risk validation gate runs first for a new champion.** A version may become champion only if a human reviewer has set the model version tag `validation.approved=true` and its validation metrics pass: `val_auc` at least 0.70, and the absolute gap between `val_mean_pred` and `val_observed_rate` at most 0.02. Missing metrics refuse the version. The thresholds are configurable starting points chosen for this project, not taken from a source. A failed gate stores and loads nothing. A challenger is not held to the gate, because shadow scoring decides nothing and produces the evidence a reviewer needs.
5. **One Triton holds champion, challenger and previous champion.** It uses the FIL backend, in an image composed with only FIL. Requests name the version.
6. **Scoring is one stable Knative Service.** When a challenger exists it is shadow scored with its own 300 ms deadline. The result goes in a `shadow` field of the decision event and never decides. Scoring reads `routing.json` from a mounted ConfigMap and its bundles from the read-only `model-bundles` bucket.
7. **Fallback.** If there is no champion in the routing, the bundle cannot load, Triton fails or times out (300 ms), or feature data is unavailable, the decision is `decide_unavailable` (manual review, never approve). Shadow failures never change the decision.
8. **Monitoring.** A daily CronJob computes the score PSI, the CSI of each input, shadow against champion, and the decision mix from `hc.scoring` events and the bundle baselines. It reports `stable` below 0.10, `investigate` from 0.10 to 0.25, `shift` above 0.25. A shift is a finding, not a failed job.
9. **GPU or CPU is decided by benchmark.** FIL has a `transfer_threshold`, and small tree models can be faster on CPU. A CPU variant of the Triton deployment exists.

**Operator steps.** Train. Review `validation.json` of the run. Tag the model version `validation.approved=true`. Set alias `champion`. To shadow a candidate, set alias `challenger` (no tag needed). To roll back, move `champion` to the previous version, which is already approved and loaded.

## Alternatives Considered

| Option | Why not |
|---|---|
| Keep BentoML, one image per model | Has every defect above. A model is small data, and an image per version adds a privileged build and a registry. |
| KServe InferenceService per version with `storageUri` and `canaryTrafficPercent` | A revision canary needs two pods. Two pods cannot both get the one GPU. A canary also means real applicants are decided by a model not yet validated. |
| KServe modelcars (OCI) | Not needed. The model is small, and it is still one image per model operationally. |
| Triton ensemble with Python-backend preprocessing | Packs a Python environment into Triton and is harder to test. The shared library plus the parity gate gives the same guarantee. Possible later. |
| MLflow webhooks instead of polling | Later. Polling is restart-safe and simpler to prove. |

## Consequences

- Promote is: review, tag, set alias `champion`. Shadow is setting alias `challenger`. Rollback is moving `champion` back, and now works because the previous version stays loaded.
- No image build per model, no privileged builder, no personal registry. `dockerhub-creds` is removed.
- The single GPU is a single point of failure. The fallback makes it a manual review, not a wrong approval.
- The golden parity gate catches code skew. It does not catch online versus offline data skew or drift. Scoring counts missing inputs (`scoring_feature_missing_total`), and the monitoring job reports PSI and CSI.
- The promoter is a privileged writer of the model repository, so it holds the only write credential. Triton and scoring are read-only.
- Reason codes come from Triton FIL `treeshap_output` and the `reason_map.json` in every bundle.
- **Not built.** Out-of-time validation: the Home Credit training table has no application date, so no later period can be held out, and the report says so rather than simulating one. Vintage bad-rate monitoring and override monitoring need loan outcome data, which this system does not collect. The validation threshold environment variables are not yet wired into the promoter (it uses the defaults).
- **Gap.** Feast in `kserve` currently reuses the serving MinIO root credentials. This breaks least privilege and is to be fixed (see [configuration and secrets](../security/configuration-and-secrets.md)).
- Decisions and shadow scores belong to the decisioning domain and are published immutably on `hc.scoring`. Monitoring is a consumer of them, not a second owner.

## Compliance

- A preprocessing equality test: `transform` equals the sklearn transformers on random data with NaN and unseen categories.
- The export self-check (`verify_serving_artifacts`) fails training on skew.
- Validation gate unit tests: missing tag, missing metrics, AUC below minimum, calibration gap above maximum.
- Promoter reconcile tests with fake MLflow, S3 and Triton: restart, rollback, hash mismatch, parity failure, gate refusal, failing challenger.
- Scoring fallback tests: Triton down, timeout, bundle missing, shadow error.
- Infrastructure tests: pinned images, no `:latest`, separate read-only and write Secrets.
- Every routing change appears as a `model.promotion` event, every refusal as `model.promotion_rejected`.

## Notes

**From sources.**

- Triton model management (explicit mode, S3 repository, a failed reload keeps the old version): [model management](https://docs.nvidia.com/deeplearning/triton-inference-server/user-guide/docs/user_guide/model_management.html).
- FIL backend settings: [model config](https://docs.nvidia.com/deeplearning/triton-inference-server/user-guide/docs/fil_backend/docs/model_config.html). SHAP output: [explainability](https://docs.nvidia.com/deeplearning/triton-inference-server/user-guide/docs/fil_backend/docs/explainability.html).
- KServe loads models from storage, not from the server image: [storage overview](https://kserve.github.io/website/docs/model-serving/storage/overview). Revision canary: [canary example](https://kserve.github.io/website/docs/model-serving/predictive-inference/rollout-strategies/canary-example).
- Minikube GPUs: [NVIDIA tutorial](https://minikube.sigs.k8s.io/docs/tutorials/nvidia/).
- MLflow webhooks: [webhooks](https://mlflow.org/docs/latest/self-hosting/webhooks/).
- Small tree models were slower on Triton GPU than on local CPU in one study: [arXiv 2312.06838](https://arxiv.org/pdf/2312.06838).
- A NotebookLM review of this design against the owner's library (quotes not independently verified): Wilson, *Machine Learning Engineering in Action*, ch. 16 pp. 475 to 476 (registry, archive older models), ch. 15 pp. 440 to 441 and 447 to 448 (online and offline availability, fallback), ch. 14 pp. 407 to 408 and 418 to 420 (aggregation lag, drift); Google Cloud MLOps levels; *Building Secure and Reliable Systems* ch. 14 (artifact integrity); SLSA v1.0; NIST SP 800-57; NIST AI 100-1 section 3.6 (impact on people).

**Credit-risk practice (via NotebookLM, quotes not independently verified).**

- Siddiqi, *Intelligent Credit Scoring*, 2nd ed.: champion and challenger scorecards (ch. 1 p. 10, ch. 12 p. 293); discrimination and calibration are separate quality criteria, and statistics alone cannot conclude a scorecard is validated (ch. 7 p. 117, ch. 10 p. 260); PSI with equal-population bins and the 0.10 and 0.25 readings (ch. 12 pp. 276 to 281, ch. 14); adverse action codes, where compliance must approve the method (ch. 10 pp. 244 to 247); overrides are tracked low-side and high-side separately, and there is no "other" reason code.
- Strengholt, *Data Management at Scale*, 2nd ed.: new data means new ownership, so decisions and shadow scores belong to the decisioning domain and are published immutable (ch. 2 p. 55); generic data services stay domain-agnostic (ch. 2 p. 53); landing zones (ch. 3 pp. 80 to 83).

The AUC minimum of 0.70 and the calibration gap of 0.02 are not in Siddiqi. They are this project's starting values for model risk to set.

**Inference, not in a source.**

- Shadow rather than canary for credit decisions. This applies NIST AI 100-1 and the version-skew warning in *Software Engineering at Google* ch. 23 to lending.
- CPU may beat GPU for this model until it is measured.
- The folder and bucket names.
- Treating the SHAP-based reason codes as equivalent to scorecard points-based adverse action codes. Compliance must approve the method (Siddiqi).
- The AUC and calibration thresholds, and the PSI floor of 1e-4 for empty bins.
