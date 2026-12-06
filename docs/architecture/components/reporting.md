# Warehouse, reporting and business impact

## ClickHouse enrichment

External and internal-history lookups supply features for the decision path. Lookup capacity and data freshness can affect feature arrival even when the operational database accepts submissions.

[Source or evidence](../../../services/loan-api/src/entrypoints/feature_consumer.py)

## Airflow publication

The status-history DAG synchronizes sources, then builds, validates and publishes reporting outputs. A publication failure can leave dashboards stale while the operational decision path continues.

[Source or evidence](../../../services/warehouse-orchestration/dags/status_history_bi.py)

## dbt and Superset

dbt builds analytical marts. Superset reads ClickHouse marts and operational reporting views. BI readers should compare publication freshness and denominators before interpreting changes in rates.

[Source or evidence](../../../platform/analytics/superset/README.md)

## Business outcomes

Paired champion and shadow results support estimated policy swaps. Bookings and delinquency require linked outcome data, observation windows and comparable cohorts. Synthetic fixtures help exercise reporting and illustrate measures.

[Source or evidence](../../03-handoff/current-state.md)

## Publication boundary

Check source sync separately from mart validation. For approval rates, identify the application denominator and distinguish automated recommendations from final outcomes. For vintage comparisons, align cohorts at the same time on book. [dbt models](../../../ml_data_mart/models) · [Lab BI recovery](../../03-handoff/lab-bi-recovery.md)

## Trace a reporting refresh

Open [status_history_bi.py](../../../services/warehouse-orchestration/dags/status_history_bi.py) and follow `sync_sources` into `build_validate_publish`. The first task copies reporting inputs. The second validates and publishes the marts built from those inputs. Follow the [dbt models](../../../ml_data_mart/models) for grain and aggregations, then the [Superset integration](../../../platform/analytics/superset) for published datasets and access. These layers let reporting refresh independently of the API. Diagnose an empty panel by checking the source rows, latest publication and chart query in that order.

[Component guide](README.md)
