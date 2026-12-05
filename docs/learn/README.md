# Learn credit-risk MLOps

Follow a credit-risk decision from submission to portfolio reporting. By the end, you can trace an application, read model and feature evidence, investigate a drift signal, and explain which business outcomes you can measure.

This course assumes basic Python, SQL and Git. Use the **read-only path** with the linked diagrams and published evidence, or the **hands-on path** with a disposable local environment. Start with the first lab before provisioning the full stack.

## Learning path

| Module | What you will do | Evidence you can produce |
| --- | --- | --- |
| 1. Frame the decision | Identify the applicant, reviewer and risk owner. Distinguish model probability, automated recommendation and final disposition. Read the [business outcomes](../01-business/business-outcomes.md) and [domain model](../architecture/domain-model.md). | A flow sketch with the decision owner and one measurable outcome. |
| 2. Follow one application | Trace PostgreSQL → CDC → Kafka → Flink → Feast → Triton → decision recorder. Work through the [guided lab](first-lab.md) with the [runtime sequences](../architecture/c4/docs/04-runtime-sequences.md). | A trace table showing the readiness event, model version and persisted decision. |
| 3. Validate model versions | Use the [model lineage handoff](../03-handoff/E7-model-lineage.md) and [feature parity guide](../03-handoff/E2-feature-catalog-and-parity.md) to explain how a feature change becomes a new candidate. | An evaluation plan with a shared holdout, ordered inputs, cohort fairness and a promotion decision. |
| 4. Investigate drift | Read the [drift and retraining drill](../architecture/drift-retraining-evidence.md). Diagnose a null spike after an upstream deployment and explain what evidence would justify retraining. | An incident note that assigns an owner, names a check and records a decision on retraining. |
| 5. Connect scores to outcomes | Use [BI recovery](../03-handoff/lab-bi-recovery.md) and [release evidence](../03-handoff/current-state.md) to define approval, override, swap-set and vintage measures. | A short stakeholder brief with a denominator, maturity window and next action for each metric. |
| 6. Make a release decision | Review the [deployment environments](../architecture/environments.md), [key management](../security/key-management.md) and [release checklist](../release/checklist.md). Complete the capstone below. | A release recommendation backed by evidence and explicit open gates. |

## Capstone

A team proposes promoting challenger v2 after a reported drift alert. Write a one-page recommendation using the [current release evidence](../03-handoff/current-state.md). Include the proposed action, the evidence needed to change it, and the team responsible for each next step.

Check your work against these criteria.

- **Reproducibility:** Identify the two model versions, the feature contract and how you would verify an independent holdout.
- **Diagnosis:** Explain one way to distinguish bad upstream inputs from a change in the applicant population.
- **Business measurement:** Separate paired shadow approval estimates from observed funding and delinquency. Include the relevant denominator and time window.
- **Release decision:** Address the recorded AUC gate, fairness, rollback and the difference between lab and production evidence.

## Reference while you learn

Use the [codebase guide](../architecture/codebase-guide.md) to locate source files, the [C4 guide](../architecture/c4/README.md) to go deeper into system design and the [runbook index](../runbooks/README.md) to look up a procedure during an incident.

Course design references: [Carnegie Mellon Eberly Center on aligning objectives and assessments](https://www.cmu.edu/teaching/assessment/basics/alignment.html) and [Diátaxis on tutorials and technical reference](https://diataxis.fr/).
