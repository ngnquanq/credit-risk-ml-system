---
title: Testing
description: Current project guide for testing.
---

`make check` is the repository-wide quality entry point for linting, import boundaries, unit/integration checks and contract drift. Integration tests use in-memory SQLite and do not require the infrastructure stack. Portal auth tests and the local end-to-end journey suite have their own pnpm commands. The test-environment E2E path is documented separately.

## Related pages

- [Test environment runbook](/credit-risk-ml-system/ops/test-environment-runbook/)
- [E16 UAT and release](/credit-risk-ml-system/ops/e16-uat-release/)
- [Repository testing instructions on GitHub](https://github.com/ngnquanq/credit-risk-ml-system#testing)
