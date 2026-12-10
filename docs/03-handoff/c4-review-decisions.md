# C4 review: decisions and open items

Date: 2026-12-10. Source: a source-code audit run while building the C4 review page. Everything below was checked with unit and integration tests or `kubectl kustomize`. Nothing was applied to a cluster.

## Changed

| Item | Change |
|---|---|
| Audit of automated decisions (G3) | The decision recorder appends to the hash-chained audit log when `audit-secrets` exists. If the append fails, the Kafka offset is not committed. |
| Free text in the audit log (R3) | Emails and runs of 8 or more digits are masked before the event is hashed. |
| Scoring in production (R8) | The prod overlay sets `SCORING_ENVIRONMENT=prod`. |
| ClickHouse (R11, partly) | The `api` user with password `api` is removed. The dbt job now passes the variables its profile requires (G6). |
| Audit page (G1) | It says the daily job checks the chain and that the page does not show the result. |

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
| Database roles (R4) | The API and the decision recorder still connect as `ops_admin`. The recorder needs only `SELECT, INSERT` on `application_status_log` and `SELECT` on `loan_applications`; the API needs data access without DDL. | Needs new secrets, a provisioning Job and a cutover that has to be exercised on a running database. |
| ClickHouse accounts (R11) | Consumers, dbt and the sync scripts still use `default` without a password, limited to the cluster network. | Every client must move in the same rollout, including the schema init Job. Do it with R4. |
| Two schedulers for the status-history sync (R12) | Two CronJobs and the `status_history_bi` DAG both exist in source. | Which one is active has to be read from a running cluster; remove the other afterwards. |
| Labelled gold export (G5) | Retraining has no export of decisions joined to outcomes. | Needs a definition of the outcome label and its maturity window from the risk owner. |
