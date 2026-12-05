# Project reviewer's guide

This guide is for instructors and reviewers evaluating the credit-risk ML project. It links each review question to the relevant design, implementation and evidence.

## Suggested review order

1. Read the [business objectives and measures](../01-business/business-outcomes.md) to understand the lending problem and stakeholders.
2. Read the [C4 context and containers](../architecture/c4/docs/02-context-and-containers.md) and [runtime sequences](../architecture/c4/docs/04-runtime-sequences.md). Follow the [codebase guide](../architecture/codebase-guide.md) into the implementation.
3. Read the [current state and release evidence](current-state.md) for the tested release candidate, lab setup and outstanding gates. Use [delivery reconciliation](delivery-reconciliation.md) to trace those gates back to requirements and ADRs.
4. Use the [guided lab](../learn/first-lab.md) to reproduce the decision path or assess it from the published evidence. The [release checklist](../release/checklist.md) lists the broader acceptance criteria.

The [technical report draft](https://ngnquanq.github.io/credit-risk-ml-system/report/) describes the research protocol. Comparative fairness results are still pending.

## Questions to verify

| Review question | Where to look | Evidence boundary |
| --- | --- | --- |
| Does a submitted application reach a recorded decision? | [Runtime sequences](../architecture/c4/docs/04-runtime-sequences.md), [decision recorder](../../services/loan-api/src/entrypoints/decision_recorder.py), [lab smoke](current-state.md) | The smoke exercised a synthetic application on the lab target. |
| How do training and serving agree on inputs? | [Lineage handoff](E7-model-lineage.md), [feature parity](E2-feature-catalog-and-parity.md), [scoring bundle checks](../../services/scoring/bundles.py) | The live online sample had partial feature coverage. Golden-row inference ran separately. |
| Is the challenger ready to promote? | [Validation code](../../services/model-lifecycle/validation), [current state](current-state.md), [drift drill](../architecture/drift-retraining-evidence.md) | Common-holdout evaluation, comparative fairness and promotion sign-off remain open. |
| What can stakeholders infer from BI? | [Business outcomes](../01-business/business-outcomes.md), [data definition](../01-business/data-definition.md), [BI recovery](lab-bi-recovery.md) | Shadow comparisons estimate policy differences. Realized loss requires mature repayment cohorts and a comparison design. |
| How are data, credentials and audit evidence protected? | [Threat model](../security/threat-model.md), [key management](../security/key-management.md), [audit handoff](E13-audit-trail.md) | Check the threat model and reconciliation for the implementation and verification state of each control. |

## Reuse and citation

Identify the repository revision used for a reproduction attempt. The December lab release candidate is based on commit `e76cded`. Include the target, model versions and whether inputs were synthetic or sourced from the Home Credit data. Cite the repository and the specific architecture or evidence page you relied on.

The source code is MIT licensed. Access to the Home Credit dataset is governed by the dataset's terms. Use the [data definition](../01-business/data-definition.md) to trace the project inputs and assumptions. [Repository license](https://github.com/ngnquanq/credit-risk-ml-system/blob/master/LICENSE)
