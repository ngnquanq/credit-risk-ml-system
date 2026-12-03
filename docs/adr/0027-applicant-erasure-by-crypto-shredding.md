# ADR-0027: Right to erasure by crypto-shredding the applicant's identity

## Status

Accepted

## Date

2026-12-03

## Deciders

Solution architect, security architect, data protection lead.

## Serves

- **Outcomes:** [O7 Data protection](../01-business/business-outcomes.md#o7-applicant-data-is-protected)
- **Epics:** [E11 Identity and access](../02-product/epics.md#e11-identity-and-access), [E13 Audit](../02-product/epics.md)
- **Quality attributes:** privacy, auditability, retention
- **Builds on:** [ADR-0014](0014-applicant-personal-data-and-opaque-ids.md) (encrypted fields, opaque ids, blind index)

## Context

An applicant can ask us to delete their personal data. A lender must also keep the record of every credit decision,
its score and reason codes, and the audit trail, for the regulatory retention period, and the model risk work
(overrides, fairness, monitoring) reads those records. ADR-0014 already keeps personal data in one table,
`applicant_identity`, outside the CDC publication, with each field encrypted under its own random data key that is
wrapped by a key-encryption key (KEK) and stored inside the token (`v1.<kid>.<nonce>.<wrapped_dek>.<nonce>.<ct>`).
Everything else is keyed by `customer_ref` and `public_id`, which carry no personal data.

## Decision

An administrator erases one applicant by calling `POST /api/v1/applications/{id}/erasure` with a reason and
`confirm: true`.

1. **What is destroyed.** In `applicant_identity` the name, citizen ID and phone tokens (and with them their wrapped
   data keys), the last-three digits, the KEK id and the HMAC blind index are set to NULL. Nothing in the live
   database can decrypt or look up the person any more. The uploaded identity documents are deleted from object
   storage. Free text that staff typed about the person is redacted to `[erased]`: case notes and the `note` of an
   override in the status log.
2. **What stays, and why.** The `loan_applications` row (financial inputs, no direct identifier), the status log
   (decisions, scores, reason codes), the reporting feed and the hash-chained audit trail stay, keyed by the opaque
   `customer_ref` and `public_id`. Credit decisions must be retained for the regulatory period and the model
   monitoring and fairness reports need them; erasing them would make decisions unexplainable and the audit chain
   unverifiable. They no longer identify a person once the identity tokens are gone. The identity row stays as a
   tombstone with `erased_at` and `erased_by` (migration 019; a check constraint says an erased row has no personal
   field and a live row has all of them). Re-applying with the same citizen ID creates a new, unrelated identity.
3. **Who.** Role `admin` only (rule `data_protection`). The auditor must not: the auditor reads the trail that
   records erasures and has to stay independent of changes to it. Underwriters, risk managers and loan officers work
   cases and must not be able to remove the evidence of their own handling. A dedicated data-protection role is the
   better long-term home; it needs a Keycloak realm change and is a follow-up.
4. **When.** Refused with 409 `application_open` until the latest status is `approved` or `rejected`, and with 409
   `review_in_progress` while a review lease exists: the reviewer still needs the person. A file stuck open is
   resolved by deciding it first.
5. **Audit.** The authorization decision (with the reason) and an `erasure` event (outcome, counts of documents and
   notes) go to the audit chain, keyed by `public_id`. No name, number or key is written.
6. **Idempotent and retryable.** A second call returns `already_erased: true` and changes nothing. Documents are
   deleted first and the database change commits once afterwards, so a storage failure leaves the data intact (503)
   and the call can be repeated.
7. **Portals.** `GET /api/v1/applications/{id}` returns `erased: true`, `applicant: null` and no documents instead of
   failing; the status, amount and decision still show. The reveal route answers "No identity recorded".

## Alternatives Considered

| Option | Pros | Cons |
|--------|------|------|
| Delete the application and all its rows | Simple to explain | Breaks decision retention, reporting and the audit chain |
| Anonymise `loan_applications` fields too | Removes quasi-identifiers (birth date) | Changes CDC-replicated rows and training data lineage; revisit if a regulator asks |
| One key per applicant held in the KMS, destroyed on request | Also kills copies in database backups | New key lifecycle and one KMS key per person; see Risks |
| Soft-delete flag only | Reversible | Data still decryptable: not erasure |

## Consequences

### Positive

Erasure is one audited call; decisions, scores and reports are unchanged; no new key service.

### Negative

Birth date, income and the other application fields stay, because the retained record needs them. An applicant
whose Keycloak account exists keeps it until it is deleted there (a separate step in the customers realm).

### Risks

Residual risk: the shredding is exact in the live database, but a database backup taken before the erasure still
holds the tokens and their wrapped keys, and the KEK that opens them is retained. Until that backup expires the
data is recoverable from it. Controls: backups expire at the backup retention period (state it in the privacy
notice); after any restore from a backup older than an erasure, replay the `erasure` events from the audit trail
(they carry `public_id`) before the system serves traffic; retire a KEK together with the last backup it protects.
A per-applicant KMS key (alternative above) would remove this window and is the upgrade if the regulator requires
immediate unrecoverability. Object storage buckets with versioning keep old object versions: the deletion must also
remove versions (bucket lifecycle) where versioning is on. The loan API's storage role needs `DeleteObject`.

## Compliance

GDPR Art. 17 and Vietnam Decree 13/2023/ND-CP (right to erasure) balanced against credit record retention;
NIST 800-53 SI-12 and MP-6; NIST 800-88 (cryptographic erase).
