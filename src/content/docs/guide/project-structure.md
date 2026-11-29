---
title: Project structure
description: Current project guide for project structure.
---

Deployable services live under `services/`; shared contracts and generated catalogs under `contracts/`; applicant/staff portals under `portals/`; Terraform and emulator tooling under `infra/`; shared cluster foundations and environment overlays under `platform/`. `notebook/` is for exploration and is not imported by production code.

## Related pages

- [ADR-0015 · Service boundaries](/credit-risk-ml-system/decisions/0015-services-layout/)
- [ADR-0017 · Platform foundation](/credit-risk-ml-system/decisions/0017-platform-foundation-layout/)
- [Repository tree on GitHub](https://github.com/ngnquanq/credit-risk-ml-system)
