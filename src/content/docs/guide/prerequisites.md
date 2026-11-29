---
title: Prerequisites
description: Current project guide for prerequisites.
---

For model-only exploration, use Python 3.10+ and Jupyter, then provide the Home Credit data files locally. The local application stack additionally uses Docker and pnpm. The full lab environment uses Docker, kubectl, Minikube and substantial host resources; its defaults are defined by the Makefile and may be overridden. Secrets belong in environment files or a secret manager, never in commits.

## Related pages

- [Repository quick start](/credit-risk-ml-system/guide/quick-start-ml-only/)
- [Test environment matrix](/credit-risk-ml-system/architecture/environments/)
- [Configuration and secrets on GitHub](https://github.com/ngnquanq/credit-risk-ml-system/blob/master/.env.example)
