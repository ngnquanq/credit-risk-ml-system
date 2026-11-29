---
title: Port forwards
description: Lab deployment notes for port forwards.
---

Port-forward targets provide local access to selected cluster services for inspection. The README lists `make pf-clickhouse` and related targets for MLflow, training MinIO, Kafka UI, PostgreSQL and Kafka. Keep these as local operator access paths; they are not public ingress endpoints.

## Related pages

- [Full stack deployment overview](/credit-risk-ml-system/guide/full-stack-deployment/)
- [Test environment runbook](/credit-risk-ml-system/ops/test-environment-runbook/)
- [Deployment architecture](/credit-risk-ml-system/architecture/c4/deployment/)
