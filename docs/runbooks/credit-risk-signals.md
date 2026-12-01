# Credit-risk signals and actions

Start with the symptom in Grafana. Validate the affected time range in Kibana and use the audit view for a business decision or access event. These views serve operators and risk owners in the lab.

| Signal | Owner and action | Exit evidence |
| --- | --- | --- |
| Synthetic portal probe exceeds 15 seconds | On-call checks Kafka lag and scoring unavailability, then filters the application ID in Kibana. Use Jaeger when the logs carry an exported trace ID. | A repeat portal probe shows the first visible disposition in time. Report actual approval/rejection separately from manual review. |
| Consumer backlog grows | Data platform owner checks the affected group, broker metrics, rebalance, consumer errors and retention. | Lag drains and application counts reconcile. |
| DLQ receives a message | On-call identifies the dependency or invalid input from structured logs. Follow the [redrive runbook](dlq-redrive.md) after recovery. | Expected records are recovered and the decision is still unique. |
| Warehouse publish is late | Data engineer opens the warehouse DAG, checks the snapshot manifest checksum, schema, keys and dbt tests, then retries the same snapshot. | Publish timestamp advances and row counts reconcile. |
| Score drift, data quality or override shifts | Model owner checks report freshness, sample count, missingness and feature-level distribution shift. If an upstream defect is confirmed, repair and validate the inputs before candidate training. Review cohort and policy changes when inputs are healthy. Promotion remains subject to the existing approval gate. | Tracking links record the signal, report, snapshot digest, DAG run and candidate or skip reason. |

## Investigation views

Import `platform/foundation/observability/logging/crs-discover.ndjson` in Kibana Saved Objects. In Discover, open **Credit risk · application and trace** and filter `crs.application_id` or `crs.trace_id` by the exact value. Some historical logs only contain IDs in `message`. **Credit risk · scheduled work** is populated once batch jobs emit the DAG run identifier. Keep identifiers out of Prometheus labels.

To run one synthetic browser probe, set `CONFIRM_LAB_SYNTHETIC=1`, `LAB_PROBE_USERNAME` and `LAB_PROBE_PASSWORD` through the lab secret mechanism and run `node portals/probes/applicant-latency.cjs`. Use `LAB_BROWSER_HOST_RESOLVER` for the lab tunnel and opt in to the test certificate with `LAB_TRUST_TEST_CERT=1` when needed. The probe uses the direct browser upload and records submit-to-first-visible-disposition, including the time to observe a status via a one-second reload interval. To publish the latest result, forward Pushgateway to `127.0.0.1:19091` and set `LAB_PROBE_PUSHGATEWAY=http://127.0.0.1:19091`. This single sample is a smoke signal. The 95% portal SLO needs a representative browser measurement.

## BI dashboard design gate

Keep Superset deployment configuration in `platform/analytics/superset`. Build and reconcile the aggregate mart before adding charts. First candidates are a decision funnel, manual-review age, and override direction by cohort. Every proposed chart must name its owner, decision, follow-up and denominator. Use the portal's case-reference-first and evidence-before-interpretation patterns without showing individual applicant data in BI.

The NotebookLM source *Intelligent Credit Scoring* distinguishes scorecard monitoring, portfolio monitoring and the responses to change. Its discussion of cohort maturity informs deferring delinquency and vintage until repayment outcomes exist. See the [project notebook](https://notebook.google.com/notebook/910ae2f8-31fd-40be-9c51-27e6432d3924).

The monitoring report's legacy `csi` field uses the PSI formula on feature distributions. Report paired shadow-score coverage and decision disagreement separately from observed portfolio outcomes. Publish delinquency only when funding and repayment records support a defined outcome window and comparable cohort maturity.
