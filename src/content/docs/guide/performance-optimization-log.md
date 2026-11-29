---
title: Performance optimization log
description: Current project guide for performance optimization log.
---

The load reports record measured bottlenecks and follow-up changes. The 2026-11-27 run exposed readiness event amplification; subsequent work made readiness edge-triggered. Capacity results at 150–200 requests/s varied substantially between runs, so they should be read with the host and run conditions, not as an SLA.

## Related pages

- [Baseline full-flow report](/credit-risk-ml-system/ops/loadtest-2026-11-27-full-flow/)
- [After-fixes report](/credit-risk-ml-system/ops/loadtest-2026-11-28-after-fixes/)
- [Capacity follow-up](/credit-risk-ml-system/ops/loadtest-2026-11-29-150/)
- [ADR-0008 · Load-test fixes](/credit-risk-ml-system/decisions/0008-load-test-fixes/)
