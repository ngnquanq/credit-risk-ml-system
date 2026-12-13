# Build from the repository root:  docker build -f services/model-lifecycle/promoter/Dockerfile -t crs/promoter:dev .
# Stage 1: Build dependencies w big image
FROM python:3.11-slim AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
COPY services/model-lifecycle/promoter/requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt

# Stage 2: Copy dependencies into a smaller image
FROM python:3.11-slim
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH="/opt/venv/bin:$PATH"
COPY --from=builder /opt/venv /opt/venv
WORKDIR /app
# The promoter, and the two shared libraries it imports. Nothing else from the repository.
COPY services/model-lifecycle/promoter/*.py /app/promoter/
# Same canonical digest implementation used by the training entrypoint.
COPY services/model-lifecycle/training/lineage.py /app/training/lineage.py
# The champion validation gate (pure function, no third-party imports); must exist at build time.
COPY services/model-lifecycle/validation/*.py /app/validation/
COPY libs/serving_bundle /app/serving_bundle
COPY libs/preprocessing /app/preprocessing
COPY libs/observability /app/observability
COPY libs/awsconfig /app/awsconfig
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin promoter && mkdir /tmp/promoter && chown promoter /tmp/promoter
USER 10001
CMD ["python", "-m", "promoter.main"]
