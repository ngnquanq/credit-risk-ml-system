FROM apache/airflow:2.10.5-python3.11

USER root
WORKDIR /opt/ml_data_mart
COPY --chown=airflow:0 ml_data_mart/ /opt/ml_data_mart/
RUN chown -R airflow:0 /opt/ml_data_mart
COPY services/warehouse-orchestration/requirements.txt /tmp/warehouse-requirements.txt
COPY services/warehouse-orchestration/requirements-dbt.txt /tmp/warehouse-requirements-dbt.txt
COPY services/warehouse-orchestration/requirements-kfp.txt /tmp/warehouse-requirements-kfp.txt
RUN python -m venv /opt/dbt-venv \
    && python -m venv /opt/kfp-venv \
    && chown -R airflow:0 /opt/dbt-venv /opt/kfp-venv
USER airflow
RUN pip install --no-cache-dir \
    --constraint "https://raw.githubusercontent.com/apache/airflow/constraints-2.10.5/constraints-3.11.txt" \
    -r /tmp/warehouse-requirements.txt
RUN /opt/dbt-venv/bin/pip install --no-cache-dir -r /tmp/warehouse-requirements-dbt.txt \
    && /opt/dbt-venv/bin/dbt deps --project-dir /opt/ml_data_mart --profiles-dir /opt/ml_data_mart
RUN /opt/kfp-venv/bin/pip install --no-cache-dir -r /tmp/warehouse-requirements-kfp.txt
COPY --chown=airflow:0 services/warehouse-orchestration/warehouse_refresh.py /opt/airflow/dags/warehouse_refresh.py
COPY --chown=airflow:0 services/warehouse-orchestration/snapshot_publication.py /opt/airflow/dags/snapshot_publication.py
COPY --chown=airflow:0 services/warehouse-orchestration/dags/refresh_credit_warehouse.py /opt/airflow/dags/refresh_credit_warehouse.py
COPY --chown=airflow:0 services/warehouse-orchestration/dags/status_history_bi.py /opt/airflow/dags/status_history_bi.py
COPY --chown=airflow:0 services/warehouse-orchestration/retraining_logic.py /opt/airflow/dags/retraining_logic.py
COPY --chown=airflow:0 services/warehouse-orchestration/dags/evaluate_credit_retraining.py /opt/airflow/dags/evaluate_credit_retraining.py
COPY --chown=airflow:0 services/warehouse-orchestration/kfp_submit.py /opt/airflow/dags/kfp_submit.py
COPY --chown=airflow:0 services/model-lifecycle/pipeline/training_pipeline.yaml /opt/airflow/dags/training_pipeline.yaml
ENV DBT_PROJECT_DIR=/opt/ml_data_mart
ENV DBT_EXECUTABLE=/opt/dbt-venv/bin/dbt
ENV KFP_CLIENT_PYTHON=/opt/kfp-venv/bin/python
