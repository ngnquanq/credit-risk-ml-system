---
title: Training infrastructure
description: Lab deployment notes for training infrastructure.
---

Kubeflow and Ray are optional lab infrastructure (`make k8s-kubeflow k8s-ray`), not prerequisites for the documented model-only quick start. The lifecycle service owns training, validation and model registration. Promotion is gated and requires an explicit review approval.

## Related pages

- [Full stack deployment overview](/credit-risk-ml-system/guide/full-stack-deployment/)
- [Test environment runbook](/credit-risk-ml-system/ops/test-environment-runbook/)
- [Deployment architecture](/credit-risk-ml-system/architecture/c4/deployment/)
