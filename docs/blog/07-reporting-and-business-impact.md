# Turning decision records into portfolio evidence

PostgreSQL is the system of record for application status and decisions. Airflow moves reporting history into the analytical pipeline, and dbt builds ClickHouse marts used by Superset. Superset also reads operational reporting views in PostgreSQL. That division gives users current operational context and lets portfolio analysis work with cohorts and aggregated decision history.

## Give each dashboard a question and a next action

| Audience | Question | Decision the view supports |
| --- | --- | --- |
| Operations | Are applications taking longer to reach a decision? | Inspect queue, feature freshness and scoring before changing staffing or capacity. |
| Model owner | Did feature coverage or score mix change after a release? | Investigate inputs and cohorts, then decide whether a candidate evaluation is warranted. |
| Risk manager | Which score bands account for approval or override changes? | Review policy and underwriter reasons before changing a cutoff. |
| Governance reviewer | Can a recommendation be traced to its model, policy and review evidence? | Escalate gaps in decision recording and follow the evidence back to its source. |

Include the denominator, time window and publication freshness. If a rate moves while an upstream mart is stale, check publication first. When a challenger only runs in shadow, paired scores estimate who would move across a cutoff. Realized delinquency needs observed repayment data, comparable time on book and a design that accounts for which applications were actually funded.

Synthetic fixtures illustrate dashboard behavior. Portfolio impact still requires mature repayment outcomes, and panel-by-panel acceptance remains open.

[Airflow DAGs](../../services/warehouse-orchestration/dags) · [dbt marts](../../ml_data_mart/models) · [Superset dashboards](../../platform/analytics/superset) · [Business outcomes](../01-business/business-outcomes.md)
