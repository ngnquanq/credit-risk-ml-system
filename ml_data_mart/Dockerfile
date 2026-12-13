FROM python:3.11-slim

# Install dbt with ClickHouse adapter
RUN pip install --no-cache-dir dbt-core dbt-clickhouse clickhouse-connect 'psycopg[binary]'

WORKDIR /dbt

# Copy the entire dbt project
COPY dbt_project.yml profiles.yml packages.yml package-lock.yml selectors.yml ./
COPY models/ models/
COPY macros/ macros/
COPY seeds/ seeds/
COPY snapshots/ snapshots/
COPY analyses/ analyses/
COPY tests/ tests/
COPY scripts/ scripts/

# Install dbt packages (dbt_utils)
RUN dbt deps --project-dir . --profiles-dir .

# dbt writes compiled SQL, logs, and run artifacts below the project directory.
RUN groupadd --system --gid 10001 dbt \
    && useradd --system --uid 10001 --gid 10001 --home-dir /dbt --no-create-home dbt \
    && chown -R dbt:dbt /dbt
USER 10001:10001

# Default: run gold target
CMD ["dbt", "run", "--project-dir", ".", "--profiles-dir", ".", "--target", "gold"]
