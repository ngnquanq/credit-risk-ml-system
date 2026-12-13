# Build from the repository root:  docker build -f services/model-lifecycle/reporting-publish/Dockerfile -t crs/reporting-publish:dev .
FROM python:3.11-slim AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
COPY services/model-lifecycle/reporting-publish/requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt

FROM python:3.11-slim
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH="/opt/venv/bin:$PATH"
COPY --from=builder /opt/venv /opt/venv
WORKDIR /app
# The job, the serving preprocessing it scores with (the same library as serving), the metric code, the ClickHouse writer
# and row helpers shared with the monitoring job, and the logging library.
COPY services/model-lifecycle/reporting-publish/*.py services/model-lifecycle/reporting-publish/thresholds.yaml /app/reporting_publish/
COPY services/model-lifecycle/validation/*.py /app/validation/
COPY services/model-lifecycle/monitoring/__init__.py services/model-lifecycle/monitoring/clickhouse_writer.py services/model-lifecycle/monitoring/publish.py /app/monitoring/
COPY services/scoring/__init__.py services/scoring/policy.py /app/scoring/
COPY contracts/policy/credit_policy.yaml /app/policy/credit_policy.yaml
COPY libs/preprocessing /app/preprocessing
COPY libs/observability /app/observability
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin publisher && mkdir /tmp/reporting-publish && chown publisher /tmp/reporting-publish
USER 10001
CMD ["python", "-m", "reporting_publish.main"]
