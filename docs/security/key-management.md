# Key management

Inventory of every key, secret and certificate in the system, who owns it, how long it may be used, how it is rotated
and what to do when it leaks. Written 2026-11-28 for the lab (Minikube) and the cloud target
([ADR-0022](../adr/0022-key-and-certificate-management.md)).

Claim: aligned with NIST SP 800-57 Part 1 Rev. 5 and mapped to SP 800-53 Rev. 5 controls ([mapping](nist-control-mapping.md)).
It is **not** a compliance claim: the lab uses cryptographic modules that are not FIPS 140 validated, and nobody has assessed it.

How to read the "Status" column: **automated** (cert-manager does it), **manual** (a documented command, an operator runs it),
**not automated yet** (the procedure is written in the [runbook](key-compromise-runbook.md) but nothing implements it),
**cloud** (needs a managed service that the lab does not have).

## Cryptoperiods

A cryptoperiod is the time a key may be used to protect data. SP 800-57 gives upper bounds; ours are shorter or equal.

| Key type | SP 800-57 bound (Table 1, section 5.3.6, p. 45) | Ours | Why |
|---|---|---|---|
| Private signature key (CA, token signing) | 1 to 3 years | CA 2 years; token signing key 6 months | Keycloak can hold an old key passive until its tokens expire |
| Symmetric key-wrapping key (PII KEK) | less than 2 years | 1 year as the active key, then re-wrap and retire | |
| Symmetric data-encryption key (PII DEK) | originator-usage period less than 2 years | one per field value, used once to encrypt it | envelope encryption: re-wrapping does not touch the data |
| HMAC blind-index key | not in the table (inference) | 2 years, versioned | a rotation needs a recompute of every stored digest |
| TLS leaf certificate | not in the table (inference) | 90 days, renewed at 30 days left | automated renewal makes short lifetimes free |
| Service passwords, client secrets, object-store keys | OWASP: automate rotation | on compromise or when a person with access leaves; scheduled once a cloud secret manager exists | |

The table values and page numbers come from a NotebookLM answer over the SP 800-57 Part 1 Rev. 5 PDF; they were not re-read
in the PDF here.

Limit on one key (OWASP Key Management Cheat Sheet): with AES-GCM and random 96-bit nonces, encrypt at most 2^32 times per
key. The PII KEK is used for one wrap per encrypted field value, so it counts. At a hypothetical 100 wraps per second the
limit is 497 days away, so a one-year KEK period stays under it, but nothing counts the wraps yet. Add a counter per KEK id
before the volume grows (open item O3).

## Inventory

Owner: the role that decides about the key. "Platform" is whoever operates the cluster, "Security" is the person who approves
rotations and compromise actions (today the same person; kept separate in the table so the cloud split is clear).

### Keys and certificates

| Key | Purpose | Algorithm, size | Owner | Where it lives | Reaches pods as | Cryptoperiod | Rotation | Evidence |
|---|---|---|---|---|---|---|---|---|
| Internal CA key (`cert-manager/crs-internal-ca-root`) | signs service certificates | ECDSA P-256 | Platform | Secret in `cert-manager` (lab: etcd, unencrypted) | not delivered; the CA certificate (public) is copied to `api-gateway/auth-ca` | 2 years, renewed 60 days before expiry, new key each time (`rotationPolicy: Always`) | automated by cert-manager | `platform/foundation/certificates/issuers/issuers.yaml`, `tests/unit/infra/test_certificates.py` |
| Login host certificate (`identity/auth-tls`) | TLS for `AUTH_HOST` at the ingress | ECDSA P-256, signed by the internal CA | Platform | Secret `auth-tls` in `identity` | read by ingress-nginx, not by our pods | 90 days, renewed 30 days before expiry | automated by cert-manager | `platform/foundation/identity/03-certificate.yaml`; lab: re-issued with a new serial after the Secret was deleted, API unaffected |
| `kserve/serving-cert` | KServe webhook | set by the KServe manifest (not checked here) | Platform | Secret `kserve-webhook-server-cert` | read by the KServe controller | set by the KServe manifest (not checked here) | automated by cert-manager | `kubectl get certificate -A` |
| Keycloak token signing keys (realms `staff`, `customers`) | sign access and ID tokens | Keycloak default `rsa-generated` (RSA, size set by Keycloak) | Security | Keycloak database (`keycloak-db`) | not delivered; the API reads the public key from the JWKS URL | target 6 months. Today: **no rotation** | **not automated yet** (S1 batch 2, W2) | `services/loan-api/src/entrypoints/api/security.py` (JWKS cache 300 s, refetch on unknown `kid`) |
| PII key-encryption keys (`APP_PII_KEKS`, ids `k2`, `k1`, ...) | wrap each field's data key | AES-256-GCM, 32 random bytes | Security | Secret `api-secrets` in `api-gateway`; operator's `.env` | environment variable of the API and decision recorder | active 1 year, then retired | manual: prepend a new `id:key` to the keyring, restart; **re-wrap job not built** (W3) | `services/loan-api/src/identity/crypto.py`, ADR-0014 |
| PII KMS key map (`APP_PII_KEY_PROVIDER=kms`, `APP_PII_KMS_KEYS`, e.g. `kms1:alias/pii-v1`) | with provider `kms`, KMS wraps each field's data key (Encrypt/Decrypt with an encryption context naming the field) instead of the local keyring; the stored key id is the short alias, the map holds the KMS key id, ARN or alias | KMS-managed (key material never leaves KMS) | Security | ConfigMap of the API (aliases are configuration, not secrets); IAM role of the pod (IRSA) for `kms:Encrypt` and `kms:Decrypt` | environment variable | KMS key rotation, or a new alias at the front of the map | add a new alias first in `APP_PII_KMS_KEYS`; existing tokens keep decrypting under their alias; re-wrap job not built | `services/loan-api/src/identity/keywrap.py` |
| PII data keys (DEK) | encrypt one field value | AES-256-GCM, 32 random bytes, one per value | the API | inside each stored token, wrapped by a KEK | never delivered | used once | re-wrapped when the KEK retires | `crypto.py` (token format `v1.<key_id>.<wrap_nonce>.<wrapped_dek>.<nonce>.<ciphertext>`) |
| Citizen-ID blind-index key (`APP_PII_HMAC_KEY`) | exact-match lookup by HMAC-SHA256 | HMAC-SHA256, 32 bytes | Security | Secret `api-secrets` | environment variable | target 2 years. Today: **unversioned, no rotation** | **not automated yet** (W3 adds versions and a recompute job) | `crypto.py` |

### Passwords, client secrets and access keys

All are created by `make` targets from environment variables, never from files in git (see
[configuration and secrets](configuration-and-secrets.md)). They are random strings; "algorithm" does not apply. A pod sees a new
value only after a restart, because they are injected as environment variables (open item O2: move the most sensitive to
read-only file mounts).

| Secret | Purpose | Owner | Where it lives | Rotation (today) | On compromise |
|---|---|---|---|---|---|
| `keycloak-admin` | Keycloak bootstrap admin | Security | Secret `identity` | manual: change in Keycloak, update the Secret | runbook R6 |
| `keycloak-db-credentials` | Keycloak database user | Platform | Secret `identity`, CloudNativePG | manual: `ALTER ROLE`, update the Secret, restart Keycloak | runbook R7 |
| `keycloak-clients` (`staff-portal`, `applicant-portal`, `decision-recorder`) | OIDC client secrets, substituted into the realm at import | Security | Secret `identity`, copy in the Keycloak database; `portal-secrets` in `portals` | manual: new secret in the client and in both Secrets, restart portals | runbook R6 |
| `api-secrets` (`OPS_DB_PASSWORD`, `MINIO_ACCESS_KEY`, `MINIO_SECRET_KEY`) | Loan API to Postgres and MinIO | Platform | Secret `api-gateway` | manual | runbook R7 |
| `db-secrets`, `cdc-db-secrets` | operational database, Debezium role | Platform | Secrets in `data-services` | manual | runbook R7 |
| `minio-root-credentials`, `model-serving-minio-credentials` | MinIO root users (data, serving) | Platform | Secrets in `data-services`, `model-serving` | manual | runbook R7 |
| `feast-registry-reader`, `feast-registry-writer`, `triton-models-reader`, `promoter-storage-writer`, `model-bundles-reader` | per-workload MinIO users limited to one bucket | Platform | Secrets in `kserve`, `feature-registry`, `model-serving` | manual: `make k8s-model-buckets` with new values | runbook R7 |
| `monitoring-clickhouse-reader` | read-only ClickHouse user for monitoring | Platform | Secret in `kserve`, delivered by an External Secrets `ExternalSecret` (`platform/foundation/external-secrets/secret-mappings/external-secrets.yaml`) from the cloud secret store; the source value is created outside the repository | refresh interval 1h after the source value changes | runbook R7 |
| `audit-secrets` (`verifier-dsn`) | audit verification job to the audit database | Platform | Secret `api-gateway`, delivered by an `ExternalSecret` of the same name | change the source value; External Secrets refreshes hourly | runbook R7 |
| `ops-db-credentials` (`username`, `password`) | operational database bootstrap (CloudNativePG) | Platform | Secret in `data-services`, delivered by an `ExternalSecret` only (not created by `make`) | change the source value; External Secrets refreshes hourly | runbook R7 |
| Lab applicant password (`~/crs-lab-user.env`) | test user for `scripts/lab/api_flow_identity.sh` | the person running the lab | file on the lab machine, mode 600 | regenerated by deleting the file | delete the user (`down` turns off the password grant) |

## Where keys are protected, and where they are not

| Requirement (SP 800-57 section 6.2.2.3, p. 67; quoted from the NotebookLM answer) | State |
|---|---|
| Secret keys in storage are encrypted with an approved algorithm in a FIPS 140 validated module, or physically protected | **Gap in the lab.** Secrets sit base64-encoded in etcd (Kubernetes documents this default). The PII values are encrypted by our code with AES-GCM (approved algorithm, library not FIPS validated). Cloud: KMS for the KEKs and etcd |
| Keys do not appear in source, build artifacts or logs (OWASP) | Gitleaks scans the full history in CI ([gate](ci-security-gate.md)). Values come from the environment |
| Access to keys is least-privilege and audited (SP 800-57 sections 9.3, 9.4) | Partly. The Role `kafka-source-role` (`platform/ml/k8s/knative/kafka-rbac.yaml`) now grants `get` on the Secret `knative-kafka-auth` only; the earlier all-Secrets gap is fixed. No API-server audit of Secret reads yet (W7) |

## Break-glass

- Who: the repository owner (single operator in the lab). Cloud: two named roles, one approves, one executes.
- What: the Keycloak master-realm admin (Secret `keycloak-admin`) and cluster-admin through the local kubeconfig. Nothing else
  grants emergency access, and there is no shared account.
- How it is recorded: the operator writes a dated entry (who, why, what changed, when closed) in the incident record named in
  the [runbook](key-compromise-runbook.md). Keycloak admin events are on for the staff realm and go to stdout; the master realm
  is not covered yet (open item O4).
- Backup of keys: the PII KEKs and the HMAC key exist only in the operator's `.env` and in the cluster Secret. Losing both
  makes every stored identity unreadable. Keep an offline copy in a password manager before real data is stored (open item O1).

## Open items

| Id | Item | Workstream |
|---|---|---|
| O1 | Offline, encrypted backup of the PII KEKs and the HMAC key; restore drill | W3 |
| O2 | Move KEKs, HMAC key and client secrets from environment variables to read-only file mounts | W4 |
| O3 | Wrap counter per KEK id and an alert well below 2^32 | W3 |
| O4 | Audit events for key operations and the Keycloak master realm | W7 |
| O5 | Token signing key rotation script | W2 |
| O6 | Re-wrap job, versioned HMAC key | W3 |
| O7 | Etcd encryption at rest in the lab; FIPS validated KMS in the cloud | W4, W8 |
| O8 | Distribute the internal CA bundle automatically (trust-manager or equivalent): today `auth-ca` is copied once by `scripts/lab/api_flow_identity.sh`, so when the root CA renews with a new key (every 2 years, `rotationPolicy: Always`) the API stops trusting the auth host until the copy is repeated | W1 follow-up |

## Sources

- NIST SP 800-57 Part 1 Rev. 5: cryptoperiod Table 1 (section 5.3.6), compromise of keys (5.5), protection of stored keys
  (6.2.2.3), key states (7), accountability and audit (9.3, 9.4). Quoted through a NotebookLM answer; pages not re-checked.
- OWASP Key Management Cheat Sheet (cryptoperiods and rotation, envelope encryption, the 2^32 AES-GCM limit) and OWASP Secrets
  Management Cheat Sheet (injection, auditing, break-glass, remediation).
- Kubernetes documentation, "Good practices for Kubernetes Secrets" (encryption at rest, least-privilege RBAC).
- Inference, not from a source: the HMAC and TLS-leaf cryptoperiods, the 497-day arithmetic (2^32 / 100 per second), and the
  statement that rotation of a pod's environment needs a restart.
