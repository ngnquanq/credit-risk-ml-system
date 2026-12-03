FROM apache/superset:6.0.0
USER root
RUN uv pip install --python /app/.venv/bin/python clickhouse-connect==0.10.0 psycopg2-binary==2.9.11 authlib==1.6.5
COPY crs_bi /app/pythonpath/crs_bi
COPY superset_config.py /app/pythonpath/superset_config.py
COPY dashboard.css /app/crs/dashboard.css
COPY provision.py /app/crs/provision.py
# Inter is served from the image: nothing is fetched from the internet at runtime.
COPY fonts/*.woff2 /app/superset/static/assets/crs/fonts/
RUN ln -s /app/pythonpath/crs_bi /app/crs/crs_bi && chmod -R a+rX /app/superset/static/assets/crs /app/pythonpath /app/crs
USER superset
