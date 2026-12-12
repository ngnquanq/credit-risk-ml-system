# C4 review: decisions and open items

Date: 2026-12-10. Source: a source-code audit run while building the C4 review page. Everything below was checked with unit and integration tests or `kubectl kustomize`. Nothing was applied to a cluster; the lab was not reachable.

## Changed

| Item | Change |
|---|---|
| Audit of automated decisions (G3) | The decision recorder appends to the hash-chained audit log when `audit-secrets` exists. If the append fails, the Kafka offset is not committed. |
| Free text in the audit log (R3) | Emails and runs of 8 or more digits are masked before the event is hashed. |
| Scoring in production (R8) | The prod overlay sets `SCORING_ENVIRONMENT=prod`. |
| ClickHouse accounts (R11, G6) | `default` answers only inside the server pod. Pipeline jobs log in as `crs_pipeline`, feature consumers as the read-only `crs_features`. Checked against a local ClickHouse 25.6. |
| Database roles (R4) | The API logs in as `crs_api`, the decision recorder as `crs_recorder`; neither can run DDL, and the status log stays append-only except the note that erasure redacts. Checked against a local PostgreSQL 16 with the repository migrations. |
| Alerting | `make k8s-alerting` installs the rules, `kafka-exporter` and routing by `owner` and `tier`. The route no longer needs a `namespace="monitoring"` label. Alerts end in the `drift-receiver` log. |
| Network (T14) | `make k8s-network-policies` refuses ingress from unlisted namespaces to `identity`, `api-gateway`, `data-services` and `feature-registry`. Static tests only. |
| Audit page (G1) | It says the daily job checks the chain and that the page does not show the result. |

## Cutover on a cluster that already runs

The order matters: the new logins must exist before the workloads that use them roll out.

1. Add `API_DB_PASSWORD`, `RECORDER_DB_PASSWORD`, `CH_PIPELINE_PASSWORD` and `CH_FEATURES_PASSWORD` to the environment file, then `make k8s-secrets`.
2. `make k8s-app-db-roles` (again after any migration that adds a table).
3. Apply `01-clickhouse.yaml` and wait for the server, then the consumers, the sync CronJobs and the dbt and load Jobs.
4. Apply the API and the decision recorder.
5. `make k8s-monitoring` (new Alertmanager setting), then `make k8s-alerting`.
6. Last, `make k8s-network-policies`. Submit one application end to end; if a call is refused, `kubectl delete -f platform/foundation/network-policies/ingress-allow-list.yaml` and add the missing namespace.

`scripts/lab/clickhouse_sort_keys.sh` connects over the network, so it needs `CLICKHOUSE_USER` and `CLICKHOUSE_PASSWORD`. For an existing AWS secret store, run `put_secrets.py` after `terraform apply` creates the two new secrets.

## Before the next production rollout

- **Scoring will not start until the credit policy is signed.** `contracts/policy/credit_policy.yaml` still holds a placeholder approver. The risk owner signs it, following [policy-review.md](../runbooks/policy-review.md). Nobody else fills these fields.
- **Redeliveries can append a second audit event** with the same `event_id`. Readers of the trail group by `event_id`.
- **Names typed into a review reason are not detected** by the mask. Reviewers use the reason code for the decision and keep personal details out of the note.

## Decided: keep as is

| Item | Decision and reason |
|---|---|
| Override that needs two people (G2) | Stays closed: the API returns 503. A single-person path would weaken the control. The four-eyes flow is separate work: a pending state, a second approver who is not the first, and expiry. |
| KFP submission in dry run (G4) | Intentional until a pipeline endpoint is chosen, as the orchestration README says. |

## Open

| Item | What is missing | Why not done here |
|---|---|---|
| Alert delivery to a person | No channel outside the cluster is configured. | The owner chooses the channel and creates its secret. |
| Network policies for `kserve`, `model-serving`, `monitoring`; egress anywhere | Only four namespaces refuse unlisted ingress. | Knative and operator traffic has to be observed on a running cluster first. |
| Two schedulers for the status-history sync (R12) | Two CronJobs and the `status_history_bi` DAG both exist in source. | Which one is active has to be read from a running cluster; remove the other afterwards. |
| Labelled gold export (G5) | Retraining has no export of decisions joined to outcomes. | Needs a definition of the outcome label and its maturity window from the risk owner. |
