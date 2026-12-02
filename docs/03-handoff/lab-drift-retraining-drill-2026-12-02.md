# Lab recovery and challenger verification

Target `eks-oss`, environment `test`, profile `mlops`, December 2, 2026.

- Both Flink submit jobs completed from latest offsets. JobManager showed the application and bureau jobs running. The jobs were submitted sequentially with 160 MiB memory requests after the original 512 MiB requests failed scheduling. This recovered processing of new events.
- After the emulator reboot, the Feast registry was empty and existing Feast workers received S3 403 errors. The registry apply job restored the object and recycled workers could read it. Smoke application `e1687169-be5f-4264-a27a-71ce3713a7f5` passed 29 API checks, produced one readiness event and recorded one decision with no new enrichment dead-letter message. The decision was a manual-review fallback. Scoring logs reported `InvalidAccessKeyId` when loading the serving bundles.
- MLflow run `9698ec9cee3f45b688701fa7b8fea5fe` registered `credit_risk_model` v2. It used one XGBoost tree, depth three, seed 42, and 23 features from `v2-no-gender`. Its holdout had 61,503 rows and AUC 0.6855. Triton routed v2 as challenger after 1,000-row parity, with maximum probability error 1.49e-8. The champion remained v1.
- Direct Triton replay on 200 identical champion golden rows produced 190 approvals, five referrals and five rejections for v1. Version 2 approved all 200. Agreement was 95%. These pairs test the loaded models on shared inputs.
- The quality and drift unit suite passed 44 tests. The updated rules passed a Kubernetes server-side dry run. The KFP trainer and Ray images built in Minikube, and the standalone 2.14.3 overlay rendered. Live alert delivery, Airflow-to-KFP submission, and registration from an alert require separate run evidence.

## Offline monitoring replay

The replay used champion golden rows and stored probabilities. The feature-only and input-dropout fixtures intentionally kept the recorded probabilities fixed so the input-side signals could be exercised independently.

| Window | Scores | Score PSI | Highest CSI | Observation |
| --- | ---: | ---: | --- | --- |
| Baseline | 1,000 | 0.010 | ORGANIZATION_TYPE 0.047 | Stable |
| Feature-only fixture | 1,000 | 0.010 | AMT_CREDIT 8.332 | CSI shift without a score alert |
| Input dropout | 400 | 4.691 | EXT_SOURCE_2 16.110 | EXT_SOURCE_2 null share 100% |
| Score shift 1 | 400 | 4.691 | EXT_SOURCE_3 0.521 | Score alert threshold exceeded |
| Score shift 2 | 450 | 3.843 | EXT_SOURCE_3 0.425 | Score alert threshold exceeded |

The scoring namespace was pointed at in-cluster MinIO while the promoter and Feast used emulator S3. Aligning the scoring namespace endpoint with the promoter and recycling scoring pods allowed loading both versioned bundles.
