"""Reconcile operational status history and refresh the aggregate BI mart."""

from __future__ import annotations

import os
import subprocess
from datetime import datetime, timedelta, timezone

from airflow.decorators import dag
from airflow.operators.python import PythonOperator


def sync_sources(**context) -> None:
    """Run both bounded source syncs, with one full reconciliation each day."""
    from airflow.hooks.base import BaseHook

    interval_end = context["data_interval_end"].astimezone(timezone.utc)
    full_scan = interval_end.hour == 0 and interval_end.minute == 0
    python = "/opt/dbt-venv/bin/python"
    project_dir = os.getenv("DBT_PROJECT_DIR", "/opt/ml_data_mart")
    env = os.environ.copy()
    env["POSTGRES_STATUS_DSN"] = BaseHook.get_connection("status_history_reader").get_uri()

    for script in ("status_history_sync.py", "decision_reporting_sync.py"):
        command = [python, f"{project_dir}/scripts/{script}"]
        if full_scan:
            command.append("--full-scan")
        # Reviewed: argv is operator deploy config, not request data; no shell.
        subprocess.run(command, check=True, env=env, timeout=1800 if full_scan else 240)  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args


def build_validate_publish(**context) -> None:
    """Run dbt build/tests against candidates before exposing either report."""
    from warehouse_refresh import ClickHouseHTTP, build_and_publish_reporting_marts

    build_and_publish_reporting_marts(context["run_id"], ClickHouseHTTP())


@dag(
    dag_id="status_history_bi",
    description="Incrementally sync status history, reconcile daily, and refresh the aggregate BI mart.",
    schedule="*/5 * * * *",
    start_date=datetime(2026, 1, 1),
    catchup=False,
    max_active_runs=1,
    default_args={
        "owner": "data-platform",
        "retries": 2,
        "retry_delay": timedelta(minutes=2),
        "execution_timeout": timedelta(hours=4),
    },
    tags=["warehouse", "bi", "status-history"],
)
def status_history_bi():
    sync = PythonOperator(
        task_id="sync_and_reconcile_sources",
        python_callable=sync_sources,
    )
    publish = PythonOperator(
        task_id="build_validate_publish_reporting_marts",
        python_callable=build_validate_publish,
    )
    sync >> publish


status_history_bi()
