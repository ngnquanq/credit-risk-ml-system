---
title: Build application images
description: Lab deployment notes for build application images.
---

Build service images into the Minikube Docker daemon before applying workloads that use them. The repository README lists `make build-api build-consumers`; inspect the target output because deployable images and build targets evolve with the service layout.

## Related pages

- [Full stack deployment overview](/credit-risk-ml-system/guide/full-stack-deployment/)
- [Test environment runbook](/credit-risk-ml-system/ops/test-environment-runbook/)
- [Deployment architecture](/credit-risk-ml-system/architecture/c4/deployment/)
