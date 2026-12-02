# ADR-0025 — Controlled human overrides

## Status

Proposed.

## Decision

A senior underwriter with staff MFA may reverse an automated approval or rejection. The original recommendation remains in the status log. The actor must differ from the applicant's submitting officer. Each application permits one override and a retry with the same event ID returns the recorded outcome.

A low-side override reverses an automated rejection and requires a valid recorded probability of default at or below 0.45. A high-side override reverses an approval. Both directions require a named code from the [override catalog](../../contracts/reason-codes/override.yaml). Optional notes stay in the operational log. The audit chain records the actor, direction, reason code and result. Reporting consumes coded outcomes.

If the deployment requires two approvers, the override stays unavailable until a second authenticated actor can review and approve the exact proposed reversal. Rollout validation includes both role and MFA denials, retries, and visibility in the audit and reporting views.

## Monitoring

Review monthly by direction, model version, score band and reason. Use the low-side investigate and action ceilings in the [reporting thresholds](../../services/model-lifecycle/reporting-publish/thresholds.yaml). Late automated scores retain the existing protections for human dispositions in [ADR-0023](0023-model-monitoring-without-evidently.md).

## Reject inference

Prefer lawful, governed bureau follow-up where it is available. Parceling with sensitivity checks over assumed bad-rate inflation by score band and augmentation are possible research alternatives. Both depend on selection assumptions and independent validation before use in policy. The release adds override records and reporting.
