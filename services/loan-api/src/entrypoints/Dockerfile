# Builder stage
FROM python:3.11-slim AS builder

WORKDIR /build
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends gcc && \
    rm -rf /var/lib/apt/lists/*

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY ./services/loan-api/src/entrypoints/requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Final runner stage
FROM python:3.11-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 
ENV PATH="/opt/venv/bin:$PATH"

COPY --from=builder /opt/venv /opt/venv
# Used by the enrichment consumers, decision recorder and audit verification job.
COPY services/loan-api/src/entrypoints/bureau_consumer.py services/loan-api/src/entrypoints/feature_consumer.py services/loan-api/src/entrypoints/decision_recorder.py /app/entrypoints/
COPY services/loan-api/src/audit /app/audit
COPY services/loan-api/src/core /app/core
COPY libs/observability /app/observability
COPY libs/transport_security /app/transport_security
COPY services/loan-api/src/decisions /app/decisions
COPY services/loan-api/src/infrastructure /app/infrastructure
ENV PYTHONPATH=/app

RUN groupadd --system --gid 10001 consumer \
    && useradd --system --uid 10001 --gid 10001 --home-dir /app --no-create-home consumer \
    && chown -R consumer:consumer /app
USER 10001:10001

CMD ["python", "entrypoints/bureau_consumer.py"]
