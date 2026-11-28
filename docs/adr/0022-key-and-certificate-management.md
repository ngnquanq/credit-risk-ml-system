# ADR-0022: Key and certificate management

## Status

Proposed. Awaiting the project owner's approval.

## Date

2026-11-28

## Deciders

Project owner (solution architect, security architect).

## Serves

- **Outcomes:** [O7 Applicant data is protected](../01-business/business-outcomes.md#o7-applicant-data-is-protected)
- **Epics:** [E9 Security baseline](../02-product/epics.md#e9-security-baseline), [E11 Identity and access](../02-product/epics.md#e11-identity-and-access)
- **Quality attributes:** security (confidentiality in transit, key lifecycle, authenticator strength), operability (renewals without outages)

## Context

Before this decision the repository had keys and secrets but no policy for them:

- The login host's certificate was made by a lab script with `openssl`: self-signed RSA-2048, 30 days, copied by hand to the API.
  cert-manager was installed (for KServe) but issued nothing of ours.
- No key had a cryptoperiod, an owner or a written recovery plan. The Keycloak token signing key, the PII key-encryption key
  (KEK) and the HMAC key never rotate.
- Customer passwords needed 10 characters and nothing checked them against common passwords.
- The lab is not FIPS 140 validated, and etcd stores Secrets unencrypted.

Threats ([threat model](../security/threat-model.md)): spoofing of the login page, tampering with tokens through a leaked signing key,
information disclosure of encrypted applicant data through a leaked KEK, credential stuffing and guessing against customer accounts.

Guidance used: NIST SP 800-57 Part 1 Rev. 5 (cryptoperiods, compromise recovery), SP 800-52 Rev. 2 (TLS), SP 800-63B-4
(passwords), SP 800-53 Rev. 5 as a control vocabulary, OWASP Key Management and Secrets Management cheat sheets, and Kubernetes
"Good practices for Secrets".

## Decision

We will:

1. **Issue certificates with cert-manager from an internal CA.** A bootstrap self-signed issuer signs a root CA certificate
   (ECDSA P-256, 2 years, renewed 60 days early, `ClusterIssuer crs-internal-ca`). Service certificates use ECDSA P-256, 90
   days, renewed 30 days early. The login host's certificate is a `Certificate` in git, its names come from `AUTH_HOST`, and the
   Loan API trusts the CA, not the leaf, so renewals need no change.
2. **Serve TLS 1.2 and 1.3 only** at the ingress. The ingress-nginx addon already does; we record it and test the lab.
3. **Set a cryptoperiod, an owner, a rotation method and a compromise action for every key**, in
   [key-management.md](../security/key-management.md) and [the runbook](../security/key-compromise-runbook.md). Cryptoperiods
   stay within the SP 800-57 upper bounds: CA 2 years, token signing 6 months, KEK 1 year, DEK single use, HMAC key 2 years.
4. **Follow SP 800-63B-4 for passwords.** Customers: at least 15 characters, maximum 64, no composition rules, no forced expiry,
   a pinned common-password blocklist. Staff keep 12 characters because they also use TOTP. A script applies the policy to live
   realms, because realm files are imported only once.
5. **Claim "aligned with and mapped to" NIST, never "compliant"**, and keep the mapping with its gaps in
   [nist-control-mapping.md](../security/nist-control-mapping.md).
6. **Defer to the cloud**: FIPS 140 validated KMS for KEKs and etcd (SC-13), a secret manager with scheduled rotation, ACME or a
   managed private CA, TLS between managed data services, workload identity instead of static keys.

## Alternatives Considered

| Option | Pros | Cons |
|--------|------|------|
| Keep the lab script and its self-signed certificate | no new moving parts | 30-day manual renewal, the API trusts one leaf, no chain to reason about |
| cert-manager with a self-signed `Certificate` per service, no CA | simplest manifests | every client must trust every leaf; renewals break trust |
| cert-manager with an internal CA (chosen) | one trust anchor, automated renewal, same manifests on the cloud with a different issuer | the root key is a Secret in the lab; the CA is a new asset to protect |
| HashiCorp Vault PKI | audit, short-lived certificates | another stateful service to run in a Minikube lab |
| Customer MFA and 8-character passwords | easier for customers | adds an MFA flow to the applicant portal; the owner has not chosen it (decision D1 of the plan) |

## Consequences

### Positive

- The login certificate renews without a human; the lab verification re-issued it with a new serial and the API kept working.
- Every key has an owner and a recovery path on paper, so an incident does not start from nothing.
- Password rules follow the current NIST text instead of composition habits.

### Negative

- A root CA key lives in a Kubernetes Secret in the lab, unencrypted at rest, until etcd encryption or a KMS exists.
- The blocklist is 10,000 entries; against a 15-character minimum few entries match. A larger list needs a different delivery
  than a ConfigMap (1 MiB limit).

### Risks

Residual risk after this decision, to accept or fix later:

- Keycloak behind the ingress is plain HTTP, and Kafka, Postgres, ClickHouse and Redis are plaintext (NetworkPolicies limit
  it; decision D2 and D3 of the plan are open).
- Token signing (W2, `scripts/ops/rotate_signing_key.py`) and PII key rotation (W3, `scripts/ops/rewrap_pii.py`) are scripts now; neither is scheduled, and real KMS has not been exercised.
- (Fixed in P1: the Knative Role now grants `get` on one Secret only.)
- Not FIPS 140 validated, so SP 800-53 SC-13 is not met in the lab.

## Compliance

- `tests/unit/infra/test_certificates.py`: issuer chain, algorithm, durations, make wiring.
- `tests/unit/infra/test_public_hosts.py`: certificate and ingress hosts come from `AUTH_HOST`.
- `tests/unit/infra/test_password_policy.py`: realm policies, blocklist checksum, mount path.
- Lab: `openssl s_client` with TLS 1.1 refused and 1.3 accepted; `scripts/ops/apply_password_policy.sh` reports no difference.

## Notes

Reserved numbers: 0020 (two deployment targets) and 0021 (environments) belong to other work.

**From sources reviewed through NotebookLM** (wording and pages supplied by the notebook; not re-checked in the PDFs): NIST SP
800-57 Part 1 Rev. 5 Table 1 (section 5.3.6, p. 45), section 5.5, section 6.2.2.3 (p. 67), sections 9.3 and 9.4; OWASP Key
Management Cheat Sheet (cryptoperiods, envelope encryption, 2^32 AES-GCM limit); OWASP Secrets Management Cheat Sheet;
Kubernetes "Good practices for Kubernetes Secrets".

**From NIST pages read through search results, not the full text:** SP 800-52 Rev. 2
(https://csrc.nist.gov/pubs/sp/800/52/r2/final), SP 800-63B-4 (https://pages.nist.gov/800-63-4/sp800-63b.html).

**Inference from the evidence and sources:** the TLS leaf, HMAC key and token signing cryptoperiods; choosing an internal CA over
Vault PKI for a single-node lab; keeping 12 characters for staff because TOTP is enforced.
