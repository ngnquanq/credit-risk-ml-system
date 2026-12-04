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

## Revised drill, run A (2026-12-03, UTC): status and evidence so far

Design: sustained score drift sends a policy review package and never retrains; supervised retraining needs new outcome labels (retraining circuit breaker); promotion stays dual-key and human. Controlled test data only.

| Step | Evidence | Status |
| --- | --- | --- |
| Alert routing | Alertmanager config `model-drift-routing` loaded. A live `CreditRiskScoreDrift` for model 1 (PSI 1.42, 17,719 scored events) is active in Alertmanager and routed to `model-owner-credit-risk`; input defects inhibit the other model alerts. | done |
| KFP on the lab | `make k8s-kubeflow-lab` (PostgreSQL, KFP-internal MinIO, no UI); `ml-pipeline` Ready. | done |
| Champion contract | Version 1 uses feature set `v2-no-gender` (23 inputs), run `8966ad1d...`, trained 2026-11-28T12:23:50Z; its lineage has no data checksum, so the breaker applies the documented `champion_lineage_grandfathered` rule. | done |
| Drill 1 (no new labels) published | 2026-12-03T18:00:19Z, 300 rows, from a one-off Job using the `snapshot-writer` identity (write limited to `credit-risk-snapshots`). | done |
| DAG run on drill 1 | Run `A-20261203T180037Z` failed in `verify_alert_and_drift`: the Airflow MinIO identity may list but not `GetObject` under `model-monitoring/reports/`. No review package, no block row, 0 KFP runs. | blocked |
| Drill 2 (new labels), 1 KFP run, 1 MLflow version without alias, replay | Not run. | pending |

Unblock: `make k8s-airflow-monitoring-access` (reads monitoring reports and snapshots, writes only `model-monitoring/policy-review/`; cannot write snapshots), run once by the user because it needs the MinIO admin account inside the MinIO pod. The champion alias and sign-off tags are not touched by any step.

### Run A evidence (UTC, 2026-12-03)

Controlled test data throughout; no `champion` alias or sign-off tag was touched.

- Evidence of drift: the real monitoring reports for model 1 cannot confirm sustained drift (input quality `insufficient_data`, every CSI feature unavailable, overlapping day windows), so the gate correctly refused them. The drill therefore used two controlled reports (`controlled_test_data: true`, PSI 0.41 and 0.52, 600 scores, healthy inputs) under `model-monitoring/reports/drill/`, selected with `MODEL_MONITORING_REPORT_PREFIX`; real evidence was not changed. The live `CreditRiskScoreDrift` payload (model 1, PSI 1.42, 17,719 scores) from Alertmanager was the trigger.
- Row 1, no new labels (snapshot `drill-nolabels-20261203T180019Z`, published 18:00:19Z through the `snapshot-writer` Job): at 18:12:02Z the DAG wrote the policy review package `model-monitoring/policy-review/1-20261203T160904Z.json` (notifies model owner and credit risk manager, no cutoff change), recorded `drift_evidence_accepted`, `policy_review_package_created` and `retraining_gate_evaluated` (`allowed=false`, "does not declare new outcome labels") in ops-db, and started 0 KFP runs in `credit-risk-retraining`.
- Row 2, new labelled data (snapshot `drill-newlabels3-20261203T182521Z`, drill id `drill-20261203b`, 300 rows): the gate allowed (note `champion_lineage_grandfathered`; champion 1 has no recorded data checksum, trained 2026-11-28T12:23:50Z). One KFP run `8134a789-bc54-45b2-90b1-b443d88167c6` was submitted at 18:25:43Z and SUCCEEDED; MLflow `credit_risk_model` version 4 was registered with no alias (aliases unchanged: champion 1, challenger 2). Replaying the trigger at 18:31:47Z returned the same run id, with no new KFP run and no new audit row.
- Problems found and fixed on the way:
  - `kfp_submit.py` failed on an experiment with no runs (`None` list); fixed.
  - The training pod wrote `feast_metadata.yaml` and `bootstrap_metrics.yaml` into a read-only working directory after registering the version; fixed in `pipeline.py` (temp directory). That failed attempt left MLflow version 3 (no alias, from run `9fb8f20f`, snapshot `drill-newlabels-20261203T181357Z`), an orphan candidate that the dual-key gate refuses.
  - Two KFP runs were created at 18:16:02Z for that first snapshot. Cause: my manual `airflow dags test` created a DAG run that the live scheduler also executed, so `start_candidate` ran twice at once and the helper's look-up-then-create is not atomic. One run (`b0049936`) was terminated. The DAG now holds a Postgres advisory lock named by the run while it submits, so a second execution finds and reuses the first run; the final run above had exactly one submission.
  - The ClickHouse user `warehouse_airflow` needed read access to the two policy tables (granted, read only).
- Left: sustained drift from real monitoring windows needs the monitoring job to read model inputs (CSI unavailable now); the Airflow env still needs the registry keys as `REGISTRY_AWS_*` from a Secret (the drill passed them from a temporary file); the image holds the old DAG until rebuilt.
