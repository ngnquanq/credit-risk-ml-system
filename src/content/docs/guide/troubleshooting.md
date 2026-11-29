---
title: Troubleshooting
description: Current project guide for troubleshooting.
---

For a slow first Kafka startup, wait for the broker StatefulSet and rerun the idempotent target. If Feast cannot reach MinIO, apply `make k8s-model-serving`. On constrained hosts, monitoring and logging are optional. Build application images into the Minikube daemon before deploying. After a reboot, resubmit Flink jobs; the test-environment runbook covers recovery and emulator-key loss.

## Related pages

- [Test environment recovery](/credit-risk-ml-system/ops/test-environment-runbook/)
- [Runbooks](/credit-risk-ml-system/ops/runbooks/)
- [GitHub troubleshooting notes](https://github.com/ngnquanq/credit-risk-ml-system#troubleshooting)
