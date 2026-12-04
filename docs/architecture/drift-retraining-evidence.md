# Drift and retraining evidence

The lab exercised two healthy, non-overlapping drift windows using controlled monitoring reports. Live monitoring reports lacked enough feature evidence to qualify on their own. Alertmanager supplied the trigger.

| Scenario | Observed result |
| --- | --- |
| Snapshot without new outcome labels | Airflow recorded the reason, wrote a policy review package and created zero training runs. |
| Labelled drill snapshot | One Kubeflow Pipelines run succeeded and registered one MLflow candidate without an alias. |
| Replay | The same trigger reused the successful run. |

The successful drill used a lab exception for the legacy champion's missing training-data checksum. The active champion and challenger aliases stayed in place. Live qualification from monitoring reports and delivery of the review package to a human recipient remain separate acceptance checks.
