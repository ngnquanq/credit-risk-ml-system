---
title: Full stack deployment
description: Current Minikube lab workflow, test environment targets, and their operational limits.
---

The platform has a complete lab workflow and a separate scripted test-environment workflow. They are related but not interchangeable: the test-environment targets provision Minikube plus an AWS Emulator, apply one of the deployment target overlays, and run explicit checks. Start with the runbook for that supported path. For the hands-on lab, use the Make targets in order and inspect their descriptions before running them.

## Test environment (recommended repeatable path)

```bash
make test-env-up TARGET=eks-oss
make test-env-e2e
make test-env-status
make test-env-down
```

The second target requires the Flink jobs to have been submitted; the scripts do not submit them. `TARGET=aws-managed` is available when its Terraform and platform target directories exist. The emulator is disposable and does not validate all AWS controls or production performance.

## Lab cluster path

The repository README documents the lab sequence: start Minikube, build service images, bring up core storage and event components, start stream jobs, load warehouse data, configure ML/model serving, and optionally add training, observability and port forwards. Exact Make target names and prerequisites can change with the repository; use `make help` and `make -n <target>` before applying a stage.

## Guides

- [Test environment runbook](/credit-risk-ml-system/ops/test-environment-runbook/)
- [Environment matrix](/credit-risk-ml-system/architecture/environments/)
- [Deployment view](/credit-risk-ml-system/architecture/c4/deployment/)
- [Cluster](/credit-risk-ml-system/guide/full-stack-deployment/phase-1-cluster/)
- [Build application images](/credit-risk-ml-system/guide/full-stack-deployment/phase-2-build-images/)
- [Core data platform](/credit-risk-ml-system/guide/full-stack-deployment/phase-3-core-data-platform/)
- [Stream processing](/credit-risk-ml-system/guide/full-stack-deployment/phase-4-stream-processing/)
- [Warehouse load](/credit-risk-ml-system/guide/full-stack-deployment/phase-5-warehouse-load/)
- [ML platform and model serving](/credit-risk-ml-system/guide/full-stack-deployment/phase-6-ml-platform/)
- [Training infrastructure](/credit-risk-ml-system/guide/full-stack-deployment/phase-7-training-infrastructure/)
- [Observability](/credit-risk-ml-system/guide/full-stack-deployment/phase-8-observability/)
- [Port forwards](/credit-risk-ml-system/guide/full-stack-deployment/phase-9-port-forwards/)
