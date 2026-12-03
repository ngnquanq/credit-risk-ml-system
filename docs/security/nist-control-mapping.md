# NIST control mapping

Maps the key, certificate and authentication measures of this repository to NIST controls and guidance, with the evidence
for each. Written 2026-11-28; lab evidence from the same day.

**What this is and is not.** The claim is "aligned with NIST SP 800-57 / 800-52 Rev. 2 / 800-63B-4 and mapped to SP 800-53
Rev. 5 controls". It is not "compliant": the lab uses cryptographic modules that are not FIPS 140 validated, and nobody has
assessed the system. **The SP 800-53 control text was not read in full**; control names (SC-8, SC-12, ...) are used as a
vocabulary and the "requirement" column is a short paraphrase to confirm against the publication. SP 800-57 statements come
from a NotebookLM answer over the PDF (pages not re-checked here). SP 800-52 Rev. 2 and SP 800-63B-4 statements come from
the NIST pages, read through search results, not the full text:

- https://csrc.nist.gov/pubs/sp/800/52/r2/final
- https://pages.nist.gov/800-63-4/sp800-63b.html

Status: **met** (implemented and checked), **partial**, **gap** (known, not fixed), **cloud** (needs a managed service the lab
does not have).

## SP 800-53 Rev. 5 controls

| Control | Requirement (short) | Implementation | Evidence | Status |
|---|---|---|---|---|
| SC-8 Transmission confidentiality and integrity | protect data in transit | The login host is served over TLS 1.2 and 1.3 only, with a certificate from the internal CA. In-cluster hops (Keycloak behind the ingress, Kafka, Postgres, ClickHouse, Redis) are plaintext, limited by NetworkPolicies. The portal and API ingresses have no `tls` block yet | Lab: `openssl s_client` TLS 1.2 and 1.3 accepted, 1.0 and 1.1 refused with alert `protocol_version` (see below); `03-certificate.yaml`; `test_public_hosts.py` | partial |
| SC-12 Cryptographic key establishment and management | manage keys through their life | Inventory with owners and cryptoperiods, compromise runbook, automated certificate rotation. Token signing key rotation is a script with four checked steps and dry-run default (W2); the signing provider is declared in the realm files. PII KEK rotation uses a composite keyring and `rewrap_pii.py` (dry run by default, resumable, audited); the HMAC key is versioned with a recompute mode (W3) | [key-management.md](key-management.md), [runbook](key-compromise-runbook.md), `test_certificates.py`, `rotate_signing_key.py`, `test_signing_keys.py`, `test_token_verifier_rotation.py`; lab: new key added, old and new tokens valid at the API, old key passive | partial |
| SC-13 Cryptographic protection | use approved, validated cryptography | Algorithms are approved ones (AES-256-GCM, ECDSA P-256, HMAC-SHA256, TLS 1.2/1.3 suites). The modules (Python `cryptography`, OpenSSL in ingress-nginx and Keycloak's JVM) are not FIPS 140 validated | `services/loan-api/src/identity/crypto.py`, `issuers.yaml` | gap in the lab, cloud (FIPS validated KMS) |
| SC-17 Public key infrastructure certificates | issue and manage certificates from an approved CA | cert-manager with a bootstrap issuer, an internal root CA (ECDSA P-256, 2 years, renewed 60 days early) and a 90-day login certificate renewed 30 days early. Lab-only CA, root key in a Secret | `platform/foundation/certificates/issuers/`, `test_certificates.py`; lab: Certificate `Ready`, new serial after the Secret was deleted | met for the login host, partial overall (other ingresses) |
| SC-28 Protection of information at rest | protect stored information | Applicant PII is encrypted per field with AES-256-GCM under a wrapped data key (ADR-0014); the data key is wrapped by the local keyring (default) or by AWS KMS (`APP_PII_KEY_PROVIDER=kms`). Kubernetes Secrets are encrypted in etcd on the lab (aescbc, `make k8s-etcd-encryption`); Keycloak and Postgres volumes are not | `crypto.py`, `scripts/security/etcd_encryption.sh` | partial |
| IA-5 Authenticator management | manage passwords, keys, tokens | Secrets created from the environment, not git; client secrets per client; brute-force protection on both realms. Token signing key rotation is scripted (not scheduled); other secrets have no scheduled rotation | `configuration-and-secrets.md`, realm files (`bruteForceProtected`, `failureFactor` 10 customers, 5 staff) | partial |
| IA-5(1) Password-based authentication | length, no composition rules, compare with common passwords | Customers: length 15, maximum 64, blocklist. Staff: length 12 with MFA, maximum 64, blocklist, history 5. No composition rules, no forced expiry. Blocklist is a 10,000-entry list (118 entries are 12 characters or longer) | `realms/*.json`, `password-blocklist/README.md`, `test_password_policy.py`; lab rejections below | met for the policy, partial for list size |
| IA-2(1) Multi-factor for privileged accounts | MFA for privileged access | Staff: `CONFIGURE_TOTP` is a default required action, the staff portal client asks for ACR `mfa`, and the API rejects staff tokens without it | `staff.json`, `security.py` (ACR check), `test_local_stack_generator.py` | partial: configured and unit-tested, enforcement end to end not exercised in this batch |
| AC-6 Least privilege | minimum access | Per-workload object-store users limited to one bucket; `automountServiceAccountToken: false` on Keycloak. One ServiceAccount per workload, tokens not mounted. The Role `kafka-source-role` now grants `get` on the Secret `knative-kafka-auth` only (`resourceNames`), which closes the earlier gap | `platform/ml/knative/kafka-rbac.yaml` (`kafka-source-role`) | partial; Role gap fixed, mapped to AC-6 for this Role only |
| AU-2 Event logging | log security-relevant events | Keycloak login events and staff admin events go to stdout and the log stack. No API-server audit of Secret reads; the rotation script prints a `key.rotation` audit line to stderr, not yet to an audit trail | `02-keycloak.yaml` (`KC_SPI_EVENTS_LISTENER_...`), `staff.json` (`adminEventsEnabled`) | partial; W7 |
| AU-9 Protection of audit information | protect audit records | The application audit trail is hash-chained and verified by a job (E13). Log storage for keys and Secrets is not protected separately | E13 handoff | partial |

## NIST SP 800-57 Part 1 Rev. 5 items

| Item | Implementation | Evidence | Status |
|---|---|---|---|
| Cryptoperiods defined per key type (5.3.6, Table 1) | CA 2 years, token signing 6 months target, KEK 1 year, DEK single use, TLS leaf 90 days | [key-management.md](key-management.md) | met (documented); enforcement only for certificates |
| Compromise-recovery plan documented (5.5) | Per key type: stop, revoke, rotate, re-protect, destroy, record | [runbook](key-compromise-runbook.md) | met (documented); mostly manual, not exercised |
| Protection of stored keys (6.2.2.3) | Secrets in etcd unencrypted; PII encrypted by our code | key-management.md section "Where keys are protected" | gap in the lab, cloud |
| Accountability and audit of key use (9.3, 9.4) | Inventory with owners; no audit events for key operations | O4 in key-management.md | gap, W7 |
| Key states and destruction (7, 8.3.4) | Token signing keys move active, passive (verify only), disabled, deleted with waits taken from the token lifetimes (script, lab-verified up to passive). Keyring keeps retired KEKs for decryption only; re-wrap job lists ids safe to remove (W3); destruction of old material follows backup retention | O5, O6, `rotate_signing_key.py` | partial for signing keys (not scheduled), partial, W3 for KEKs |
| AES-GCM limit of 2^32 encryptions per key (OWASP) | KEK period 1 year; no counter | O3 | partial |

## NIST SP 800-52 Rev. 2 (TLS servers)

| Guidance | Implementation | Evidence | Status |
|---|---|---|---|
| Support TLS 1.2 and 1.3; never TLS 1.0 or SSL; TLS 1.1 not used | ingress-nginx addon default `ssl_protocols TLSv1.2 TLSv1.3` (no patch needed) | lab `nginx.conf` and `s_client` runs below | met for the login host |
| Approved cipher suites, approved key sizes and curves | ECDSA P-256 certificate; the addon's default suite list is AEAD only, but includes `DHE-RSA-*` suites, which need approved finite-field groups that were not checked | lab `ssl_ciphers` line | partial |

## NIST SP 800-63B-4 (passwords)

| Guidance | Implementation | Evidence | Status |
|---|---|---|---|
| At least 15 characters when the password is the only factor; 8 allowed as part of MFA | customers 15, staff 12 (with TOTP) | realm files | met |
| Accept at least 64 characters | `maxLength(64)` in both realms; lab rejects 65 and accepts 16 | lab output below | met |
| No composition rules; no periodic change | none configured; `passwordHistory(5)` on staff is not a periodic-change rule | `test_password_policy.py` | met |
| Compare against a list of common or breached passwords | `passwordBlacklist` with the pinned SecLists `Pwdb_top-10000` | lab rejections below | partial (small list) |
| Throttle failed attempts | `bruteForceProtected` in both realms | realm files | met (configuration) |

The wording of the 63B-4 items above was confirmed only from search results; check the final text before quoting it.

## Lab evidence, 2026-11-28

Certificates: `kubectl get certificate -A` shows `crs-internal-ca-root` (namespace `cert-manager`) and `auth-tls`
(namespace `identity`) Ready; ClusterIssuers `crs-selfsigned-bootstrap` and `crs-internal-ca` Ready. The login certificate
has ECDSA P-256 (`prime256v1`), signature `ecdsa-with-SHA256`, issuer `CN=crs-internal-ca`, SAN equal to `AUTH_HOST`,
valid 90 days (2026-11-28 to 2027-02-26), renewal time 2027-01-27.

TLS against the ingress (OpenSSL 3.0.13, a config that lifts the client's own minimum so that the server decides):

| Option | Result |
|---|---|
| `-tls1` | server alert `protocol version` (70), no handshake |
| `-tls1_1` | server alert `protocol version` (70), no handshake |
| `-tls1_2` | `TLSv1.2`, `ECDHE-ECDSA-AES128-GCM-SHA256`, certificate verified against the internal CA |
| `-tls1_3` | `TLSv1.3`, `TLS_AES_256_GCM_SHA384` |

Token validation: after `scripts/lab/api_flow_identity.sh up` a valid applicant token gets HTTP 200 from
`/api/v1/me/applications` and a garbage token 401; both API pods fetch the realm JWKS over TLS (200). After `down` the same
token still gets 200 and both pods still fetch the JWKS. After deleting Secret `auth-tls`, cert-manager issued a new leaf (new
serial) and the pods fetched the JWKS again without any change to the API.

Password policy, applied with `scripts/ops/apply_password_policy.sh --apply` (a second dry run reports both realms "same"),
checked with `kcadm set-password` on throw-away users, deleted afterwards:

| Realm | Case | Result |
|---|---|---|
| customers | 14 random characters | rejected: minimum length 15 |
| customers | blocklisted 15-character entry | rejected: password is blacklisted |
| customers | 65 random characters | rejected: maximum length 64 |
| customers | 16 random characters | accepted |
| staff | 11 random characters | rejected: minimum length 12 |
| staff | blocklisted 12-character entry | rejected: password is blacklisted |
| staff | 65 random characters | rejected: maximum length 64 |
| staff | 12 random characters | accepted |

## Gaps that remain

In-cluster TLS (Kafka, Redis, ClickHouse, Keycloak behind the ingress), etcd encryption, FIPS validated modules, the
Secrets RBAC gap, real-KMS exercise of the PII rotation, a schedule for the signing key rotation, audit of key operations. They are tracked in
[key-management.md](key-management.md) (open items) and ADR-0022.
