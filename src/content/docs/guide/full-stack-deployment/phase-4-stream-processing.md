---
title: Stream processing
description: Lab deployment notes for stream processing.
---

Stream processing depends on Kafka topics, the bureau and feature consumers, and Flink. `make k8s-streaming` deploys the stream layer, but lab Flink jobs are submitted by the lab scripts. Test-environment targets also require the Flink jobs as a user step; see the runbook.

## Related pages

- [Full stack deployment overview](/credit-risk-ml-system/guide/full-stack-deployment/)
- [Test environment runbook](/credit-risk-ml-system/ops/test-environment-runbook/)
- [Deployment architecture](/credit-risk-ml-system/architecture/c4/deployment/)
