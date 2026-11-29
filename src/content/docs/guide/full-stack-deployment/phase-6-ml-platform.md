---
title: ML platform and model serving
description: Lab deployment notes for ml platform and model serving.
---

The current serving design uses MLflow model versions, an immutable serving bundle, a stateless promoter, Triton FIL and a scoring service. The lab targets include `make k8s-model-serving k8s-model-buckets`, `make k8s-triton k8s-promoter`, `make k8s-scoring k8s-model-monitoring`, and `make k8s-feature-registry`. The accepted end-to-end flow and gates are documented in Model serving.

## Related pages

- [Full stack deployment overview](/credit-risk-ml-system/guide/full-stack-deployment/)
- [Test environment runbook](/credit-risk-ml-system/ops/test-environment-runbook/)
- [Deployment architecture](/credit-risk-ml-system/architecture/c4/deployment/)
