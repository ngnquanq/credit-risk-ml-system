# ml_data_mart

The dbt project that builds the ClickHouse marts for training and reporting. It is run by the warehouse orchestration, not by hand, in production-like environments.

## How it is run

| Caller | Command (from `services/warehouse-orchestration/warehouse_refresh.py`) | Target database |
|---|---|---|
| Snapshot publication | `dbt build --target gold` over the whole project | A run-specific candidate database `application_mart_<snapshot suffix>`, published only after every dbt test passes |
| Reporting marts | `dbt build --target gold --select <the nine reporting marts>` | A run-specific candidate `application_mart_reporting_<hash>`; each table is then swapped into `application_mart` |

The target database comes from `DBT_TARGET_DATABASE` (default `application_mart`) and the host from `DBT_CLICKHOUSE_HOST`. Credentials come from `CLICKHOUSE_USER` and `CLICKHOUSE_PASSWORD`. The project directory is also the profiles directory (`profiles.yml`).

## Reporting marts

`mart_status_history_daily`, `mart_decision_reporting_daily`, `mart_decision_mix_daily`, `mart_final_score_daily`, `mart_override_matrix_daily`, `mart_reason_codes_daily`, `mart_review_outcomes_daily`, `mart_challenger_swap_daily`, `mart_challenger_agreement_daily`. The list lives in `REPORTING_MARTS` in `warehouse_refresh.py`; this page must follow it.

## Prerequisites

- The bridge views and the `application_dwh` source tables exist (created by the warehouse bootstrap in `platform/analytics/data-warehouse`).
- `model_monitoring` tables exist before `mart_final_score_daily` is built; the reporting publication creates them from `ddl/model_monitoring.sql`.
- Run `dbt deps` once; the pinned packages are in `packages.yml` and `package-lock.yml`.

## Layout

- `models/staging`: `stg_application_train` and its schema; sources are declared in `models/sources.yml`.
- `models/warehouse`: schema definitions only (`shema.yaml`, the file name is misspelled in the repository).
- `models/mart`: training marts (`mart_application`, `mart_application_train`, bureau and card features) and the reporting marts above. Column documentation and tests are in `models/mart/schema.yml`.
- `ddl/`: ClickHouse tables that dbt does not own, such as `model_monitoring`.

## Not here yet

There are no named dbt selectors: the reporting selection is a list in Python. Adding selectors to `dbt_project.yml` would let the snapshot and the reporting DAGs share one definition.
