# ClickHouse training and reporting marts

Warehouse orchestration runs this dbt project with the `gold` target and uses
the project directory as the profiles directory. For a manual run, install
`dbt-clickhouse` and run `dbt deps` from this directory to install the locked
packages. Set `DBT_CLICKHOUSE_HOST`, `CLICKHOUSE_USER`, and
`CLICKHOUSE_PASSWORD`. Set `DBT_TARGET_DATABASE` to the database where dbt can
build the candidate tables and views.

## Snapshot publication

`dbt build --target gold --profiles-dir . --selector snapshot` builds the
whole project and runs its tests. The DAG loads the immutable snapshot CSVs
into a run-specific staging database and sets `WAREHOUSE_SOURCE_DATABASE` to
that database. For a manual run, point it at a populated snapshot staging
database with the application, bureau, previous application, POS cash, and
credit card source tables. Because this selector builds the whole project,
it also needs the reporting sources below. The DAG publishes the candidate
only after the build and tests pass.

## Operational reporting

`dbt build --target gold --profiles-dir . --selector operational_reporting`
builds the nine marts listed in `selectors.yml`. It reads the operational
mirrors `application_dwh.application_status_log` and
`application_dwh.decision_reporting_feed`, plus
`model_monitoring.model_score_bin_edges` for the score distribution. Run the
operational BI sync to populate the mirrors and the reporting publisher to
populate score-bin edges for the reported model versions. The reporting DAG
applies `ddl/model_monitoring.sql` before building, then validates the
candidate tables before swapping them into `application_mart`.
