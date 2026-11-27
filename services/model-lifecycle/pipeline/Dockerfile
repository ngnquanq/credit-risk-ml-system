ARG BASE_IMAGE=python:3.11-slim
FROM ${BASE_IMAGE}
COPY services/model-lifecycle/training/feature_preprocessing.py /opt/credit-risk/feature_preprocessing.py
COPY services/model-lifecycle/training/serving_export.py /opt/credit-risk/serving_export.py
COPY libs/preprocessing/ /opt/credit-risk/preprocessing/
COPY services/model-lifecycle/validation/ /opt/credit-risk/validation/
ENV PYTHONPATH=/opt/credit-risk

COPY contracts/feature_catalog/ /opt/credit-risk/feature_catalog/
