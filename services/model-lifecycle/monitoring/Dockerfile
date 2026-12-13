# Build from the repository root:  docker build -f services/model-lifecycle/monitoring/Dockerfile -t crs/model-monitoring:dev .
FROM python:3.11-slim AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
COPY services/model-lifecycle/monitoring/requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt

FROM python:3.11-slim
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH="/opt/venv/bin:$PATH"
COPY --from=builder /opt/venv /opt/venv
WORKDIR /app
# The job, the validation package it shares bins and PSI arithmetic with, and the logging library.
COPY services/model-lifecycle/monitoring/*.py /app/monitoring/
COPY services/model-lifecycle/validation/*.py /app/validation/
COPY libs/serving_bundle /app/serving_bundle
COPY libs/observability /app/observability
COPY libs/transport_security /app/transport_security
COPY libs/awsconfig /app/awsconfig
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin monitoring && mkdir /tmp/monitoring && chown monitoring /tmp/monitoring
USER 10001
CMD ["python", "-m", "monitoring.main"]
