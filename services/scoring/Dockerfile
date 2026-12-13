# Scoring service. Build context: the repository root.
#   docker build -f services/scoring/Dockerfile -t dev.local/crs/scoring:<tag> .
#
# Only the scoring code and the two shared libraries it imports go in. The model is not in the image: the
# service reads model bundles from object storage and calls Triton. Feast needs no repo files either: it reads the
# registry from object storage and the service writes feature_store.yaml from its environment at start.

FROM python:3.11-slim AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
COPY services/scoring/requirements.txt .
RUN pip install --prefix=/install -r requirements.txt \
    # SQLAlchemy[mypy] (a Feast dependency) pulls in mypy, which is only a type checker.
    && rm -rf /install/lib/python3.11/site-packages/mypy /install/lib/python3.11/site-packages/mypyc \
              /install/lib/python3.11/site-packages/mypy-* /install/lib/python3.11/site-packages/mypy_extensions* \
              /install/lib/python3.11/site-packages/*__mypyc*.so \
    && find /install -name '__pycache__' -type d -prune -exec rm -rf {} +

FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app HOME=/tmp
# Build tools are not needed at run time.
RUN pip uninstall -y pip setuptools wheel >/dev/null 2>&1; useradd --system --uid 10001 --no-create-home scoring
COPY --from=builder /install /usr/local
WORKDIR /app
COPY services/scoring/__init__.py services/scoring/app.py services/scoring/bundles.py services/scoring/config.py services/scoring/coverage.py services/scoring/feature_bins.py \
     services/scoring/engine.py services/scoring/explain.py services/scoring/features.py services/scoring/metrics.py \
     services/scoring/policy.py services/scoring/registry.py services/scoring/routing.py services/scoring/schemas.py \
     services/scoring/tracing.py \
     services/scoring/triton.py ./scoring/
COPY contracts/policy/credit_policy.yaml ./policy/credit_policy.yaml
COPY libs/serving_bundle ./serving_bundle
COPY libs/preprocessing ./preprocessing
COPY libs/observability ./observability
COPY libs/awsconfig ./awsconfig
USER 10001
EXPOSE 8080
CMD ["uvicorn", "--factory", "scoring.app:build_app", "--host", "0.0.0.0", "--port", "8080"]
