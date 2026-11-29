---
title: Core data platform
description: Lab deployment notes for core data platform.
---

The core layer includes PostgreSQL, PgBouncer, Kafka, Debezium, ClickHouse, MinIO, the API and decision recorder. The lab entry point is `make k8s-core`; initialize topics with `make k8s-kafka-topics`. Use `make -n` first to review the actions.

## Related pages

- [Full stack deployment overview](/credit-risk-ml-system/guide/full-stack-deployment/)
- [Test environment runbook](/credit-risk-ml-system/ops/test-environment-runbook/)
- [Deployment architecture](/credit-risk-ml-system/architecture/c4/deployment/)
