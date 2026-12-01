FROM apache/superset:6.0.0
USER root
RUN uv pip install --python /app/.venv/bin/python clickhouse-connect==0.10.0 psycopg2-binary==2.9.11
COPY superset_config.py /app/pythonpath/superset_config.py
COPY dashboard.css /app/crs/dashboard.css
COPY provision.py /app/crs/provision.py
USER superset
