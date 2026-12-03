# Lab BI recovery

## Restore the scheduled jobs

Run these from the repository root on the lab host, with the `mlops` Kubernetes context available.

```bash
bash scripts/lab/apply_warehouse_airflow_clickhouse_user.sh
bash scripts/lab/provision_monitoring_report_writer.sh
bash scripts/lab/provision_reporting_training_data.sh data/complete_feature_dataset.csv
```

Airflow reuses `warehouse-airflow-secrets`. The monitoring writer can put objects only under the training bucket's `model-monitoring/reports/` prefix. Keep the training CSV in protected lab storage and seed the PVC from the champion's original training snapshot. The publisher mounts that volume read-only, and verifies the rebuilt holdout against the champion bundle's score bins. Reapply the bootstrap after recreating the publisher CronJob in the lab. For a new model version, publish its labelled holdout as a governed MLflow artifact.

Use a new job name for each smoke run. Run publish first so monitoring can read the score bins.

```bash
suffix=$(date +%s)
kubectl --context mlops -n kserve create job --from=cronjob/reporting-publish "reporting-publish-smoke-$suffix"
kubectl --context mlops -n kserve wait --for=condition=complete "job/reporting-publish-smoke-$suffix" --timeout=180s
kubectl --context mlops -n kserve logs "job/reporting-publish-smoke-$suffix"
kubectl --context mlops -n kserve create job --from=cronjob/model-monitoring "model-monitoring-smoke-$suffix"
kubectl --context mlops -n kserve wait --for=condition=complete "job/model-monitoring-smoke-$suffix" --timeout=180s
kubectl --context mlops -n kserve logs "job/model-monitoring-smoke-$suffix"
```

Check that publish reports `failed: {}` and writes both development tables. Check the monitoring report status for each metric. A successful job can still report insufficient CSI coverage.

## Exercise the score bands with synthetic bureau history

The application API resolves identity to an opaque internal customer reference. Existing warehouse bureau rows belong to historical source IDs. Passing a historical ID into the application payload cannot establish that linkage. On December 2, 2026, neither `mart_application` nor `mart_bureau_features` matched any of 500 recently scored lab applications sampled via their warehouse join keys.

For a lab fixture, create synthetic applicants with the normal identity resolver and seed synthetic source history keyed to their resulting references. Seed through the lab's upstream data path, wait for feature materialization, and submit once per applicant through the ordinary API. Tag the cohort and exclude it from business performance reporting. Include multiple risk scenarios and verify which score bands the current champion actually reaches at the deployed cutoffs of 0.25 and 0.35. Confirm the recorded decisions and reasons in the operations database before refreshing Airflow and Superset. Use the staff review simulator on referrals with a dedicated MFA test user, and report manual outcomes separately from automatic rejections. Treat missing coverage of a score band as a test result.

For ongoing CSI, capture decision-time feature evidence under the model and feature-set version. Use versioned, access-controlled bin counts where possible and keep raw features out of logs and dashboards. Compare against the matching development baseline, include the eligible and covered scored counts, and report insufficient coverage explicitly. Join on the same decision and feature version so updates to current warehouse features cannot alter historical CSI.

## Object storage

On the lab (target eks-oss) all object storage is in-cluster MinIO, with the keys of each bucket owner in the S3-style secrets (see [object storage on the lab](test-env-runbook.md#object-storage-on-the-lab)). If scoring reports `InvalidAccessKeyId` or `bundle_load_failed`, a secret holds the emulator key pair against a MinIO endpoint: re-run `make target-eks-oss-put-secrets ENV=test APPLY=1` (without `--emulator-credentials`), force the External Secrets sync (`kubectl annotate externalsecret ... force-sync=$(date +%s) --overwrite`) and restart the readers (scoring, Triton, promoter, feast-stream, monitoring). An emulator restart empties Secrets Manager and KMS only; re-put the secrets and restart the pods that read them.

## Staff and Superset sign-in

The lab's existing Keycloak realm needed the Superset client and the `model_owner` role added separately from the realm import. The client uses the definition in `platform/foundation/identity/realms/staff.json` and its credential is in the `superset` key of `identity/keycloak-clients`.

A test user completed password and TOTP for both clients, but the live browser flow issued `acr=1`. Keep the application's `acr=mfa` requirement in place. Configure a staff browser flow that sets Level of Authentication 2 after successful OTP, and map `mfa` to that level. Verify that the actual browser callback issues `acr=mfa` and that a password-only session cannot satisfy the MFA requirement. Then verify the `model_owner` dashboard grants before switching Superset out of lab break-glass mode. [Keycloak step-up authentication](https://www.keycloak.org/docs/latest/server_admin/#_step-up-flow)
