---
title: Warehouse load
description: Lab deployment notes for warehouse load.
---

Load the source CSVs into the analytical store and build the ClickHouse marts with `make k8s-load-dwh`. The data files are local inputs, not repository assets. The downstream feature and scoring path depends on the expected marts being available.

## Related pages

- [Full stack deployment overview](/credit-risk-ml-system/guide/full-stack-deployment/)
- [Test environment runbook](/credit-risk-ml-system/ops/test-environment-runbook/)
- [Deployment architecture](/credit-risk-ml-system/architecture/c4/deployment/)
