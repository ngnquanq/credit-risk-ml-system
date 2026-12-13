ARG BASE_IMAGE=python:3.11-slim
#checkov:skip=CKV_DOCKER_7:BASE_IMAGE defaults to a pinned tag; checkov does not resolve ARG defaults
FROM ${BASE_IMAGE}
COPY services/model-lifecycle/training/feature_preprocessing.py /opt/credit-risk/feature_preprocessing.py
COPY services/model-lifecycle/training/lineage.py /opt/credit-risk/lineage.py
COPY services/model-lifecycle/training/serving_export.py /opt/credit-risk/serving_export.py
COPY services/model-lifecycle/training/registration_artifacts.py /opt/credit-risk/registration_artifacts.py
COPY services/model-lifecycle/training/pipeline_splits.py /opt/credit-risk/pipeline_splits.py
COPY libs/serving_bundle/ /opt/credit-risk/serving_bundle/
COPY libs/preprocessing/ /opt/credit-risk/preprocessing/
COPY services/model-lifecycle/validation/ /opt/credit-risk/validation/
ENV PYTHONPATH=/opt/credit-risk

COPY contracts/feature_catalog/ /opt/credit-risk/feature_catalog/

RUN groupadd --system --gid 10001 pipeline \
    && useradd --system --uid 10001 --gid 10001 --home-dir /tmp --no-create-home pipeline \
    && chown -R pipeline:pipeline /opt/credit-risk
ENV HOME=/tmp
USER 10001:10001
