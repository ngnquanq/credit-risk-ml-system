---
title: Local development (no Kubernetes)
description: Current project guide for local development (no kubernetes).
---

The local demo runs Keycloak, PostgreSQL, Redis and MinIO in Docker, then starts the real API and both Next.js portals. It uses demo data and pre-seeded decisions; Kafka, Flink, Feast and model inference are not part of this local path. Start with `make local-ui-up`, run `make local-api`, then use `pnpm dev:staff` and `pnpm dev:applicant` from `portals/`. Stop and wipe the local stack with `make local-ui-down`.

## Related pages

- [Local stack runbook on GitHub](https://github.com/ngnquanq/credit-risk-ml-system/blob/master/scripts/local/README.md)
- [Sign-in and permissions](/credit-risk-ml-system/security/authn-authz/)
