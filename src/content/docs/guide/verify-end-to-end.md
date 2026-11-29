---
title: Verify end to end
description: Current project guide for verify end to end.
---

The full test-environment check uses `make test-env-e2e`: it exercises authenticated API submission and verifies identity, readiness, dead-letter, PII and Triton behavior. Check `make test-env-status` first. The runbook lists the checks, expected conditions and cases the emulator cannot prove.

## Related pages

- [Test environment runbook](/credit-risk-ml-system/ops/test-environment-runbook/)
- [E3 · Exactly-once readiness](/credit-risk-ml-system/delivery/e3-readiness/)
- [E5 · Decision delivery](/credit-risk-ml-system/delivery/e5-decision-delivery/)
