# Protecting applicant data through review and recovery

An application carries identity data needed for intake and authorized review. The event and reporting paths primarily need application references, decisions and operational evidence. Keeping personal data outside those paths reduces the number of systems that need to read it and limits what can show up in an event replay or dashboard export.

Keycloak and the portals provide role-based access to applicant and staff workflows. The API owns authorization and field-level handling of identity data. TLS protects supported links in transit. Encryption and key management address stored identity data, while scoped access to operational databases and documents constrains which workloads can retrieve it. The deployment target matters: the Minikube lab and AWS production overlays have different security controls and acceptance evidence.

## Follow the data across three trust boundaries

The applicant starts in the public portal. Staff use their own portal to review or override a decision. After an erasure, operators must preserve that outcome when they recover the data stores.

```mermaid
flowchart TB
    A["1 · Applicant portal → Loan API"]
    B["2 · Staff portal → Loan API and audit trail"]
    C["3 · Backup → Recovered database and document storage"]
    A --> B --> C
```

**Reading key.** Each box names the systems involved in one case. The arrows show the reading order. Staff review and restore happen only when needed.

## Three security decisions along the loan journey

A threat describes what could happen. A weakness describes the condition that makes it possible. The risk is the business impact and the circumstances that make it plausible. Each case below connects those three questions to a control, a check, and the exposure that remains.

### 1. An applicant opens someone else's case

| Assessment | What it means for this platform |
| --- | --- |
| Threat and weakness | An authenticated applicant uses another case reference. A case-read endpoint that skips ownership checks would make the request succeed. |
| Risk | Cross-account disclosure of loan data. An opaque reference makes guessing harder, while a reference shared or leaked elsewhere would still reach the API. |
| Control | The API checks ownership on the case read. Unknown and malformed references return the same `404` response. |
| Evidence | The access-control suite contains a test for reading one's own case and auditing a denied cross-account read. A separate test checks that unknown and malformed references return the same response. |
| Residual risk | New endpoints that resolve case references need the same authorization check. Document access has a separate storage path to verify. |

[Threats T03 and T24](../security/threat-model.md#2-threats-and-mitigations) · [Authorization design](../architecture/authn-authz.md) · [Access-control tests](../../tests/integration/api/test_access_control.py#L58) · [Public status test](../../tests/integration/api/test_personal_data.py#L64)

### 2. A staff member changes a decision outside their authority

| Assessment | What it means for this platform |
| --- | --- |
| Threat and weakness | A staff member decides their own submission, reverses a decision without the required authority, or disputes a change. An endpoint that trusts portal visibility or records too little about the change makes this possible. |
| Risk | An unauthorized credit decision affects the applicant and makes the final disposition harder to explain or reconstruct. The exposure exists even when the caller has a valid staff session. |
| Control | The API checks separation of duties on review. The override endpoint restricts the role, requires a reason code, records the action in the audit trail and refuses a single-actor override when independent approval is required. |
| Evidence | The integration suite contains checks for self-review denial, role-scoped and audited overrides, and rejection when the independent approval requirement applies. |
| Residual risk | The independent approval requirement is configuration-dependent. Verify its effective setting on the deployment and separately verify the audit trail's resistance to privileged changes. |

[Threats T05, T10, T11 and T23](../security/threat-model.md#2-threats-and-mitigations) · [Override decision](../adr/0025-controlled-human-overrides.md) · [Review tests](../../tests/integration/api/test_access_control.py#L96) · [Override tests](../../tests/integration/api/test_access_control.py#L371)

### 3. A restore makes erased applicant data accessible again

| Assessment | What it means for this platform |
| --- | --- |
| Threat and weakness | A snapshot predates an erasure. Restoring it can reintroduce identity material or a reference to a deleted document if erasures are not reconciled before traffic resumes. |
| Risk | Previously erased personal data could become readable again. Exposure depends on the snapshot age, recoverable keys, and the state of document storage. |
| Control | Replay recorded erasures after restore. Verify that the API cannot expose the erased document and that the object is absent from storage in the scope of the drill. |
| Evidence | The scratch PostgreSQL drill verified the audit chain and replayed a synthetic erasure. A separate MinIO test verified object deletion and exposed a stale database pointer in the deployed API image. A subsequent fixture test verified the service patch. |
| Residual risk | The release evidence remains open until the patch is deployed and a document-bearing restore passes through the normal API path. |

[Recovery review gap](../security/threat-model.md#open-review-gaps) · [Erasure decision](../adr/0027-applicant-erasure-by-crypto-shredding.md) · [Replay tests](../../tests/unit/ops/test_replay_erasures.py)

## Continue reading

Start with the threat model for the full trust-boundary map, control owners and verification checks. Continue to the AWS chapter to see how the same workload boundaries map onto two deployment designs.

[Threat model and verification](../security/threat-model.md) · [Next chapter · Two AWS deployment designs](01-two-ways-to-run-a-credit-risk-platform-on-aws.md)
