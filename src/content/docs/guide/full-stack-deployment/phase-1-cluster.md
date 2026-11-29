---
title: Cluster
description: Lab deployment notes for cluster.
---

The lab starts the `mlops` Minikube profile and its baseline ingress, metrics-server, storage and networking components. Resource defaults are set in the Makefile. For the emulator-backed test environment, use `make test-env-up TARGET=eks-oss`, which owns cluster startup and provisioning.

## Related pages

- [Full stack deployment overview](/credit-risk-ml-system/guide/full-stack-deployment/)
- [Test environment runbook](/credit-risk-ml-system/ops/test-environment-runbook/)
- [Deployment architecture](/credit-risk-ml-system/architecture/c4/deployment/)
