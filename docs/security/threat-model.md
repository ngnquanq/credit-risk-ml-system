# Threat model

STRIDE per trust boundary for the target design ([E11 Identity and access](../02-product/epics.md#e11-identity-and-access)–[E15](../02-product/epics.md#e15-resilience-and-failover)). Reviewed at every release ([checklist 3.1](../release/checklist.md#3-security)). Status: **Designed** = the mitigation is in a handoff package; **Built** = implemented and tested; **Accepted** = a written risk acceptance.

Start with the [security and recovery walkthrough](../blog/06-security-and-recovery.md) for three examples from the loan journey. Then use the map below to locate a trust boundary, the threat table to find the control, and the ownership table to find the verification check.

## 1. Data flow and trust boundaries

```mermaid
flowchart LR
    subgraph Internet["TB1 Internet"]
        A[Applicant browser]
    end
    subgraph Staff["TB2 Staff network"]
        S[Staff browser]
    end
    subgraph Edge["TB3 Cluster edge"]
        PI[Public ingress<br/>rate limits]
        II[Internal ingress<br/>source allow-list]
    end
    subgraph Apps["TB4 Application namespaces"]
        AP[Applicant portal BFF]
        SP[Staff portal BFF]
        KC[Keycloak]
        API[Loan API]
        REC[Decision recorder]
    end
    subgraph Data["TB5 Data plane"]
        PG[(Ops DB)]
        AU[(Audit DB)]
        K[[Kafka]]
        M[(MinIO documents)]
        SC[Scoring + Feast]
    end
    A --> PI --> AP
    S --> II --> SP
    A -. sign-in .-> KC
    S -. sign-in + TOTP .-> KC
    AP --> API
    SP --> API
    API --> PG
    API --> AU
    API --> M
    A -. presigned PUT .-> M
    PG -. CDC .-> K --> SC --> K --> REC --> PG
    REC --> AU
```

## 2. Threats and mitigations

| ID | Boundary | STRIDE | Threat | Mitigation | Epic | Status |
|---|---|---|---|---|---|---|
| T01 | TB1→TB3 | Spoofing | Credential stuffing against applicant accounts | Keycloak brute-force detection; rate limits on the public ingress; verified email | [E11 Identity and access](../02-product/epics.md#e11-identity-and-access), [E12](../02-product/epics.md#e12-staff-and-applicant-portals) | Designed |
| T02 | TB2→TB3 | Spoofing | Stolen staff password | TOTP required in the `staff` realm; API rejects staff tokens without `acr=mfa` | [E11 Identity and access](../02-product/epics.md#e11-identity-and-access) | Designed |
| T03 | TB1→TB4 | Elevation | Applicant reads another applicant's file by changing the id (IDOR) | Ownership check in the policy; denial audited; Playwright and API tests | [E11 Identity and access](../02-product/epics.md#e11-identity-and-access), [E12](../02-product/epics.md#e12-staff-and-applicant-portals) | Designed |
| T04 | TB2→TB4 | Elevation | Loan officer reads files from another branch | `branch_id` from the token, never from the request; policy condition `same_branch` | [E11 Identity and access](../02-product/epics.md#e11-identity-and-access) | Designed |
| T05 | TB4 | Tampering | Underwriter approves their own submission | Separation-of-duties rule; audit event | [E11 Identity and access](../02-product/epics.md#e11-identity-and-access), [E13](../02-product/epics.md#e13-audit-trail) | Designed |
| T06 | TB4 | Tampering | One risk manager loosens the bands | Four-eyes state machine; DB check `approved_by <> proposed_by` | [E11 Identity and access](../02-product/epics.md#e11-identity-and-access) | Designed |
| T07 | TB1 | Information disclosure | Token theft through XSS | BFF: tokens never reach the browser; httpOnly `__Host-` cookie; strict CSP with nonces | [E12 Portals](../02-product/epics.md#e12-staff-and-applicant-portals) | Designed |
| T08 | TB1 | Tampering | Cross-site request forgery on portal mutations | CSRF token bound to the session plus an `Origin` check; `SameSite=Lax` | [E12 Portals](../02-product/epics.md#e12-staff-and-applicant-portals) | Designed |
| T09 | TB4 | Spoofing | Forged JWT (`alg=none`, foreign issuer, wrong audience) | Issuer allow-list, audience check, RS256 only, JWKS from the issuer | [E11 Identity and access](../02-product/epics.md#e11-identity-and-access) | Designed |
| T10 | TB4→TB5 | Repudiation | Staff deny having overridden a decision | Append-only, hash-chained audit with actor and mandatory reason | [E13 Audit trail](../02-product/epics.md#e13-audit-trail) | Designed |
| T11 | TB5 | Tampering | Someone edits audit rows | INSERT-only role; daily chain verification; owner role break-glass only; chain head to WORM storage (follow-up) | [E13 Audit trail](../02-product/epics.md#e13-audit-trail) | Designed; WORM accepted as follow-up |
| T12 | TB1→TB5 | Tampering | Malicious upload (executable, oversized file) | Presigned URL limited to type, extension and size; content type enforced; no server-side processing of documents | [E1 Intake](../02-product/epics.md#e1-application-intake-and-document-capture) | Partly built (type and extension) |
| T13 | TB5 | Information disclosure | PII in logs or model artifacts | Logs: structured fields without PII, sampled check at release; MLflow registration stores a schema-only signature | [E9 Security baseline](../02-product/epics.md#e9-security-baseline), [E13](../02-product/epics.md#e13-audit-trail) | Designed |
| T14 | TB4/TB5 | Information disclosure | Lateral movement between namespaces | NetworkPolicies: `portals` is default deny both ways; `identity`, `api-gateway`, `data-services`, `feature-registry` refuse ingress from unlisted namespaces (`make k8s-network-policies`, not yet exercised on a cluster) | [E9 Security baseline](../02-product/epics.md#e9-security-baseline) | Designed |
| T15 | TB5 | Information disclosure | Kafka traffic in plaintext inside the cluster | AWS targets: aws-managed uses MSK with TLS and SASL/SCRAM-SHA-512 (Terraform `modules/msk`); eks-oss prod runs the in-cluster broker with a TLS plus SCRAM listener (`platform/targets/eks-oss/components/kafka-secure`), clients read credentials from Secrets; ACLs are enforced and the Knative KafkaSource/KafkaSinks, the KafkaChannel and model monitoring each have their own least-privilege SCRAM user (`components/kafka-client-users`). **Open items:** (1) the data-plane clients (Flink, Feast, consumers, decision recorder, Connect, Schema Registry, Kafka UI, topic Job) still share one SCRAM user that is a broker super user; plan: one SCRAM user and ACL set per client, then drop the super user. (2) The KafkaChannel authentication keys (`auth.secret.ref.name` in `kafka-channel-config`) and the channel's ACL operations are taken from the Knative docs and not yet proven on a cluster. The lab (Minikube, emulator) keeps plaintext Kafka: accepted lab risk, limited by NetworkPolicies | [E9 Security baseline](../02-product/epics.md#e9-security-baseline) | Designed for AWS targets (rendered and unit-tested, not applied); two open items; lab accepted |
| T16 | TB5 | Denial of service | Scoring outage leads to automatic approvals | Fallback is `manual_review` only, enforced by type and a property test | [E15 Resilience and failover](../02-product/epics.md#e15-resilience-and-failover) | Designed |
| T17 | TB1→TB3 | Denial of service | Application flood from the internet | Ingress rate limits per IP; Keycloak registration throttling; review-queue alert | [E12 Portals](../02-product/epics.md#e12-staff-and-applicant-portals), [E15](../02-product/epics.md#e15-resilience-and-failover) | Designed |
| T18 | Supply chain | Tampering | Compromised dependency or base image | Pinned versions and digests; `pip-audit`, `npm audit`, trivy; gitleaks | [E9 Security baseline](../02-product/epics.md#e9-security-baseline), [E16](../02-product/epics.md#e16-uat-and-release-readiness) | Designed |
| T19 | Model | Tampering | Unreviewed model promoted to Production | Registration gate; promotion audited; feature set pinned by digest | [E6 Governed model](../02-product/epics.md#e6-fair-governed-credit-model), [E7](../02-product/epics.md#e7-automated-traceable-model-promotion), [E13](../02-product/epics.md#e13-audit-trail) | Designed |
| T20 | Model | Information disclosure | Model or reasons reveal protected attributes | Protected features excluded from sets; proxies excluded from reasons; fairness audit | [E6 Governed model](../02-product/epics.md#e6-fair-governed-credit-model), [E14](../02-product/epics.md#e14-explainability) | Designed |
| T21 | TB2→TB4 | Information disclosure | Staff browse customers they do not serve (curiosity, relatives) | Profile only for the application being handled; lookup by exact ID with a purpose; monthly review of lookups | [E11 Identity and access](../02-product/epics.md#e11-identity-and-access), ADR-0013 | Designed |
| T22 | TB2→TB4 | Tampering | Officer coaches applicants to game inputs using model contributions | Officers see plain-language reasons only; contributions limited to underwriters; inputs verified by documents | [E14 Explainability](../02-product/epics.md#e14-explainability), ADR-0013 | Designed |
| T23 | TB4 | Elevation | Officer with a sales target decides borderline cases | Maker–checker: officers cannot decide; underwriters cannot review their own submissions | [E11 Identity and access](../02-product/epics.md#e11-identity-and-access), ADR-0013 | Designed |
| T24 | TB1→TB3 | Information disclosure | Personal data or amounts in URLs end up in history, proxy logs and Referer headers; sequential ids are enumerated | Opaque `public_id` in every URL; estimator draft behind an httpOnly cookie; citizen-ID lookup in a POST body; same 404 for unknown and guessed ids; `Referrer-Policy: no-referrer` | [E11 Identity and access](../02-product/epics.md#e11-identity-and-access), [E12](../02-product/epics.md#e12-staff-and-applicant-portals), ADR-0014 | Implemented |
| T25 | TB2→TB4 | Information disclosure | Staff copy citizen IDs and phones in bulk | Masked by default; `identity:reveal` only for the handling officer or an underwriter in review, with an audited reason; values never logged or audited; `no-store` | [E11 Identity and access](../02-product/epics.md#e11-identity-and-access), ADR-0014 | Implemented |
| T26 | TB4 | Information disclosure | Database, CDC stream or warehouse dump exposes identities | `applicant_identity` outside the CDC publication; per-field AES-256-GCM with wrapped data keys; keyed HMAC for lookup; KEKs in Secrets (KMS follow-up) | [E11 Identity and access](../02-product/epics.md#e11-identity-and-access), ADR-0014 | Implemented |
| T27 | TB1→TB4 | Tampering | Uploads of executables or huge files, or attaching someone else's document | Presigned POST policy pins key, type and size (10 MB); document ids must carry the caller's HMAC prefix and exist; CSP `connect-src` allows only the storage origin; 90-day expiry | [E12 Portals](../02-product/epics.md#e12-staff-and-applicant-portals), ADR-0014 | Implemented |
| T28 | TB4 | Denial of service | A dead dependency (warehouse) exhausts the shared thread pool and stalls unrelated requests | Warehouse and storage calls on their own executors with connect, query and borrow timeouts; no half-built connection pool | [E15 Resilience and failover](../02-product/epics.md#e15-resilience-and-failover) | Implemented |

## 3. Diagram and control ownership

Open the [editable ten-page draw.io workspace](../../assets/threat-model/credit-risk-platform.drawio) or start with the [overview](../../assets/threat-model/01-overview.svg). Each map entry references a threat above and preserves its recorded implementation status. Owners are accountable roles for review.

| Threat | View | Flow | Review owner |
|---|---|---|---|
| T01 | [02-applicant](../../assets/threat-model/02-applicant.svg) | F01 | Platform |
| T02 | [03-staff](../../assets/threat-model/03-staff.svg) | F06 | Identity |
| T03 | [02-applicant](../../assets/threat-model/02-applicant.svg) | F03 | Loan API |
| T04 | [03-staff](../../assets/threat-model/03-staff.svg) | F03 | Loan API |
| T05 | [03-staff](../../assets/threat-model/03-staff.svg) | F03 | Credit Risk |
| T06 | [03-staff](../../assets/threat-model/03-staff.svg) | F03 | Credit Risk |
| T07 | [02-applicant](../../assets/threat-model/02-applicant.svg) | F02 | Portal |
| T08 | [02-applicant](../../assets/threat-model/02-applicant.svg) | F02 | Portal |
| T09 | [02-applicant](../../assets/threat-model/02-applicant.svg) | F03 | Loan API |
| T10 | [03-staff](../../assets/threat-model/03-staff.svg) | F04 | Audit |
| T11 | [03-staff](../../assets/threat-model/03-staff.svg) | F04 | Audit |
| T12 | [02-applicant](../../assets/threat-model/02-applicant.svg) | F07 | Storage |
| T13 | [08-telemetry](../../assets/threat-model/08-telemetry.svg) | F04 | Observability |
| T14 | [09-supply](../../assets/threat-model/09-supply.svg) | F06 | Platform |
| T15 | [04-streaming](../../assets/threat-model/04-streaming.svg) | F02 | Streaming |
| T16 | [05-scoring](../../assets/threat-model/05-scoring.svg) | F07/F08 | Scoring |
| T17 | [02-applicant](../../assets/threat-model/02-applicant.svg) | F01 | Platform |
| T18 | [09-supply](../../assets/threat-model/09-supply.svg) | F02 | Release Engineering |
| T19 | [06-model](../../assets/threat-model/06-model.svg) | F04/F05 | Model Risk |
| T20 | [06-model](../../assets/threat-model/06-model.svg) | F02 | Model Risk |
| T21 | [03-staff](../../assets/threat-model/03-staff.svg) | F03 | Loan API |
| T22 | [03-staff](../../assets/threat-model/03-staff.svg) | F03 | Credit Risk |
| T23 | [03-staff](../../assets/threat-model/03-staff.svg) | F03 | Credit Risk |
| T24 | [02-applicant](../../assets/threat-model/02-applicant.svg) | F02 | Portal |
| T25 | [03-staff](../../assets/threat-model/03-staff.svg) | F03/F04 | Loan API |
| T26 | [04-streaming](../../assets/threat-model/04-streaming.svg) | F01 | Data Engineering |
| T27 | [02-applicant](../../assets/threat-model/02-applicant.svg) | F07 | Storage |
| T28 | [04-streaming](../../assets/threat-model/04-streaming.svg) | F04 | Loan API |

### Priority verification

| Review item | Evidence or acceptance check |
|---|---|
| Portal certificate and T17 intake throttling | Verify the hostname and CA from a default browser trust configuration, then check HTTP redirect and 429 handling. The portal certificate binding remains open. |
| T03, T04, T05 and T23 authorization | [API access-control tests](../../tests/integration/api/test_access_control.py). Verify wrong owner and wrong branch are denied and separation of duties is enforced. |
| T11 audit integrity | [Audit tests](../../tests/unit/audit/test_audit.py). Verify write-role limits and hash-chain verification. External immutable anchoring remains a follow-up. |
| T13 telemetry and artifacts | Check a synthetic identity marker in log and registry exports. Validate masking and artifact contents before asserting coverage. |
| T15 Kafka transport | Check the configured TLS and ACLs per target. Preserve test versus production scope. |
| T16 scoring fallback | Check the [lab drill record](../03-handoff/delivery-reconciliation.md) and match accepted IDs to manual review statuses without approvals from missing scores. |
| T19 model promotion | [Dual-key tests](../../tests/unit/training/test_dual_key.py). Verify refusal without the required approvals and preserve current routing. |
| Restore and erasure | [Replay tests](../../tests/unit/ops/test_replay_erasures.py). Verify replay is idempotent and keep document-bearing restore open until demonstrated. |

### Open review gaps

- [Applicant intake](../../assets/threat-model/02-applicant.svg): validate browser trust and review the scope of plaintext upstream and session hops.
- [BI reporting](../../assets/threat-model/07-reporting.svg): confirm effective dataset grants and row visibility with the viewer roles.
- [Recovery](../../assets/threat-model/10-recovery.svg): reconcile an erased case with documents after restore and verify access and object version handling.

## 4. Assumptions

- Single-node Minikube; a node compromise is out of scope.
- The `staff` realm stands in for a corporate directory, and the internal ingress allow-list stands in for a VPN or zero-trust proxy.
- Credentials once committed to git history were rotated; history was not rewritten (decision recorded in [E9 Security baseline](../02-product/epics.md#e9-security-baseline)).
