# ADR-0026 — Dual-key promotion to champion

## Status

Accepted.

## Date

2026-12-03

## Deciders

Solution architect, security architect, model risk owner.

## Serves

- **Outcomes:** [Governed model decisions](../01-business/business-outcomes.md)
- **Epics:** [E6 Fair, governed credit model](../02-product/epics.md#e6-fair-governed-credit-model)
- **Quality attributes:** security (separation of duties), auditability

## Context

A champion decides credit for people. Until now the gate (`validation/gate.py`, `champion_ready`) needed the tag
`validation.approved`, which one person could set. SR 11-7 asks for effective challenge: development and independent
validation are different people, and Siddiqi (*Intelligent Credit Scoring*, ch. 2 and 13) lists model owner,
validation and risk management as separate sign-off stages. The threat model names one insider promoting their own
model (Tampering, Elevation of privilege). The registry already records `signoff.<stage>` tags that the governance
dashboard reads.

## Decision

We will refuse a new champion unless two different people have signed, and neither is the run's author.

1. Model version tags `signoff.development` (model owner) and `signoff.model_validation` (independent validation)
   must both be `approved@<UTC time>`, and `signoff.<stage>.by` must name the signer.
2. The two signers must differ (case-insensitive), and neither may equal the run's own author: the run tags
   `mlflow.user` or `trained_by`, which the promoter copies into the gate input as `run.mlflow.user` and
   `run.trained_by`.
3. When the version carries the tag `policy.change=true` (a policy-file change ships with the model),
   `signoff.risk_management` is also required, from a third distinct signer.
4. A challenger (shadow scoring) needs no sign-off; the reconciler gates only a version that is about to become
   champion.
5. Sign-offs are recorded with `python -m validation.signoff --version N --stage S --by NAME`, which writes both tags,
   refuses a stage that is already signed, refuses the run's author and a person who signed another stage, and prints
   a JSON audit event. The E13 hash-chained trail belongs to the loan API and is not reachable from the registry, so
   the stdout event is the record for now.
6. Champion version 1 predates the rule and is grandfathered: it is not demoted, and the rule applies to new
   promotions. The exemption is the list `VALIDATION_GRANDFATHERED_VERSIONS` (default `1`); `VALIDATION_REQUIRE_DUAL_KEY=false`
   switches the rule off for a lab.

## Alternatives Considered

| Option | Pros | Cons |
|--------|------|------|
| Single `validation.approved` tag (before) | Simple | One person can approve their own model |
| Registry permissions only (MLflow has no per-tag authorization) | No code | Not enforceable on a shared tracking server |
| Signed attestations (sigstore) per sign-off | Strong non-repudiation | Heavy for the current team size; revisit |

## Consequences

### Positive

Promotion needs two independent humans; the gate states every missing key. The governance dashboard keeps reading
the same tags.

### Negative

Promotion takes longer, and with a one-person lab team the rule can only be exercised with two named identities.

### Risks

Residual risk: signer names are text written by whoever can write registry tags, so a registry administrator can
forge both. The control stops accidental or single-person promotion, not a colluding or privileged insider; closing
that needs write access to `signoff.*` limited to the validation role (tracking-server proxy or attestation).
The run author is read from MLflow run tags, which the trainer controls.

## Compliance

SR 11-7 (effective challenge, independent validation), NIST 800-53 AC-5 (separation of duties).

## Verification

`tests/unit/training/test_dual_key.py`: one key missing refused, same signer twice refused, author signing refused,
both present accepted, challenger path ungated, version 1 grandfathered, CLI refusals.

## Notes

Gate: `services/model-lifecycle/validation/gate.py`. CLI: `services/model-lifecycle/validation/signoff.py`.
