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
| Keycloak token signing keys (realms `staff`, `customers`) | sign access and ID tokens | Keycloak default `rsa-generated` (RSA, size set by Keycloak) | Security | Keycloak database (`keycloak-db`) | not delivered; the API reads the public key from the JWKS URL | 6 months. Declared in the realm files (`rsa-generated`, priority 100, 2048 bits, RS256) | script `scripts/ops/rotate_signing_key.py` in four checked steps (add, passivate, disable, delete), dry run by default; `add` is scheduled by the suspended CronJob `signing-key-rotation` (every 6 months, see below); the later steps are started by an operator | `scripts/ops/rotate_signing_key.py`, `tests/unit/infra/test_signing_keys.py`, `tests/unit/api/test_token_verifier_rotation.py`, `security.py` (JWKS cache 300 s, refetch on unknown `kid`); lab run in the section below |
| PII key-encryption keys (`APP_PII_KEKS`, ids `k2`, `k1`, ...) | wrap each field's data key | AES-256-GCM, 32 random bytes | Security | Secret `api-secrets` in `api-gateway`; operator's `.env` | read-only file `/var/run/crs-keys/APP_PII_KEKS` (Secret volume, mode 0400, `APP_PII_KEKS_FILE`) in the API; environment variable only as a dev fallback that logs a warning | active 1 year, then retired | manual: prepend a new `id:key` to the keyring, restart, then `scripts/ops/rewrap_pii.py --apply` (see below) | `services/loan-api/src/identity/crypto.py`, ADR-0014 |
| PII KMS key map (`APP_PII_KEY_PROVIDER=kms`, `APP_PII_KMS_KEYS`, e.g. `kms1:alias/pii-v1`) | with provider `kms`, KMS wraps each field's data key (Encrypt/Decrypt with an encryption context naming the field) instead of the local keyring; the stored key id is the short alias, the map holds the KMS key id, ARN or alias | KMS-managed (key material never leaves KMS) | Security | ConfigMap of the API (aliases are configuration, not secrets); IAM role of the pod (IRSA) for `kms:Encrypt` and `kms:Decrypt` | environment variable | KMS key rotation, or a new alias at the front of the map | add a new alias first in `APP_PII_KMS_KEYS`; existing tokens keep decrypting under their alias until `scripts/ops/rewrap_pii.py --apply` re-wraps them | `services/loan-api/src/identity/keywrap.py` |
| PII data keys (DEK) | encrypt one field value | AES-256-GCM, 32 random bytes, one per value | the API | inside each stored token, wrapped by a KEK | never delivered | used once | re-wrapped when the KEK retires | `crypto.py` (token format `v1.<key_id>.<wrap_nonce>.<wrapped_dek>.<nonce>.<ciphertext>`) |
| Citizen-ID blind-index key (`APP_PII_HMAC_KEY`) | exact-match lookup by HMAC-SHA256 | HMAC-SHA256, 32 bytes | Security | Secret `api-secrets` | read-only file `/var/run/crs-keys/APP_PII_HMAC_KEY` (`APP_PII_HMAC_KEY_FILE`), environment variable only as a dev fallback | target 2 years. Versioned `<id>:<digest>` (legacy bare digest = `h1`), keyring `h2:<b64>,h1:<b64>` | `scripts/ops/rewrap_pii.py --apply --recompute-hmac` (W3) | `crypto.py` |

### Passwords, client secrets and access keys

All are created by `make` targets from environment variables, never from files in git (see
[configuration and secrets](configuration-and-secrets.md)). They are random strings; "algorithm" does not apply. A pod sees a new
value only after a restart, because they are injected as environment variables. O2 moved the PII KEKs and the HMAC key to
read-only files (below); the OIDC client secrets are still environment variables of the two portals (open: they are Next.js
pods outside the Python loader).

| Secret | Purpose | Owner | Where it lives | Rotation (today) | On compromise |
|---|---|---|---|---|---|
| `keycloak-admin` | Keycloak bootstrap admin | Security | Secret `identity` | manual: change in Keycloak, update the Secret | runbook R6 |
| `keycloak-db-credentials` | Keycloak database user | Platform | Secret `identity`, CloudNativePG | manual: `ALTER ROLE`, update the Secret, restart Keycloak | runbook R7 |
| `keycloak-clients` (`staff-portal`, `applicant-portal`, `decision-recorder`) | OIDC client secrets, substituted into the realm at import | Security | Secret `identity`, copy in the Keycloak database; `portal-secrets` in `portals` | manual: new secret in the client and in both Secrets, restart portals | runbook R6 |
| `api-secrets` (`OPS_DB_PASSWORD`, `MINIO_ACCESS_KEY`, `MINIO_SECRET_KEY`) | Loan API to Postgres and MinIO | Platform | Secret `api-gateway` | manual | runbook R7 |
| `app-db-secrets` (copied into `api-secrets`) | passwords of `crs_api` and `crs_recorder` | Platform | Secrets in `data-services`, `api-gateway` | manual: new value, `make k8s-app-db-roles`, restart | runbook R7 |
| `clickhouse-credentials` | `crs_pipeline` and `crs_features` | Platform | Secret in `data-services` | manual: new value, restart ClickHouse and its clients | runbook R7 |
| `db-secrets`, `cdc-db-secrets` | operational database, Debezium role | Platform | Secrets in `data-services` | manual | runbook R7 |
| `minio-root-credentials`, `model-serving-minio-credentials` | MinIO root users (data, serving) | Platform | Secrets in `data-services`, `model-serving` | manual | runbook R7 |
| `feast-registry-reader`, `feast-registry-writer`, `triton-models-reader`, `promoter-storage-writer`, `model-bundles-reader` | per-workload MinIO users limited to one bucket | Platform | Secrets in `kserve`, `feature-registry`, `model-serving` | manual: `make k8s-model-buckets` with new values | runbook R7 |
| `monitoring-clickhouse-reader` | read-only ClickHouse user for monitoring | Platform | Secret in `kserve`, delivered by an External Secrets `ExternalSecret` (`platform/foundation/external-secrets/secret-mappings/external-secrets.yaml`) from the cloud secret store; the source value is created outside the repository | refresh interval 1h after the source value changes | runbook R7 |
| `audit-secrets` (`verifier-dsn`) | audit verification job to the audit database | Platform | Secret `api-gateway`, delivered by an `ExternalSecret` of the same name | change the source value; External Secrets refreshes hourly | runbook R7 |
| `ops-db-credentials` (`username`, `password`) | operational database bootstrap (CloudNativePG) | Platform | Secret in `data-services`, delivered by an `ExternalSecret` only (not created by `make`) | change the source value; External Secrets refreshes hourly | runbook R7 |
| Lab applicant password (`~/crs-lab-user.env`) | test user for `scripts/lab/api_flow_identity.sh` | the person running the lab | file on the lab machine, mode 600 | regenerated by deleting the file | delete the user (`down` turns off the password grant) |

## Token signing key rotation (W2)

`scripts/ops/rotate_signing_key.py <step> --realm <staff|customers> [--apply]` drives Keycloak through `kcadm` inside the pod
`identity/keycloak-0`. The admin login uses the pod's own environment (Secret `keycloak-admin`), so no credential reaches the
script. The script reads only `id`, `name`, `providerId` and the three settings `priority`, `enabled`, `active` of each provider,
never a key, and prints provider names, key ids and states.

| Step | Effect | Allowed when |
|---|---|---|
| `status` | lists the RSA signing providers | always |
| `add` | creates `rsa-<UTC time>` with priority = highest + 100. Keycloak signs new tokens with the highest-priority active key at once; the old key stays active and in the JWKS | exactly one active provider and no passive one |
| `passivate` | older active providers become passive: still in the JWKS (they verify), never sign | the newest provider is at least WAIT old |
| `disable` | passive providers leave the JWKS; their tokens fail verification | WAIT after passivation, and an active key remains |
| `delete` | the disabled provider is removed | GRACE after disabling, and an active key remains |

WAIT is `max(accessTokenLifespan, ssoSessionMaxLifespan)` of the realm (300 s and 28800 s today, so 8 h), read from Keycloak.
GRACE defaults to the same value. The state is kept in the provider name (`rsa-<created>`, then `-passive-<time>`, then
`-disabled-<time>`; the provider that comes from the realm file is `rsa-generated`), so a step needs no other storage and an
interrupted run can be repeated. `--wait-seconds` and `--grace-seconds` exist for lab tests and are shown in the output when used.
Each run prints one JSON line (`key.rotation`, realm, step, key ids, result) to stderr and, when `APP_AUDIT_DATABASE_URL` or
`--audit-url-file` is set, appends a `signing_key_rotation` event to the E13 hash-chained trail (see "Audit events for key
operations"). If that write fails the script exits 4 after the rotation was done.

How the API follows: it caches the JWKS for 300 s and refetches once when a token carries an unknown `kid` (unit test
`test_token_verifier_rotation.py`). So a new key is accepted at once without a restart. A key removed from the JWKS is still
accepted by an API pod that holds the old set, for at most 300 s. For a planned rotation this does not matter, because disable
happens long after the last token signed by the old key has expired. For a compromise it does: see the
[runbook](key-compromise-runbook.md) (R3).

Realm files: `platform/foundation/identity/realms/{staff,customers}.json` declare the provider, so a new realm starts with a known
signing key. Realm files are imported only when a realm does not exist, so an existing realm already has Keycloak's default
provider with the same name and priority; the rotation script works on both.

Lab verification, 2026-11-28, realm `customers` (Keycloak 26.0.7, API behind the internal CA):

1. A token minted before the rotation (kid `NeRvKw7d...`): API answers 200.
2. `add` dry run lists the action and changes nothing. `add --apply`: new provider `rsa-20261128T111602Z`, priority 200,
   kid `A9uEutgS...`; two active signing keys in the JWKS.
3. Right after: the old token still gets 200; a token minted now carries the new kid and gets 200.
4. `passivate` with the natural WAIT (8 h) is refused ("too early: 6 s old"). With `--wait-seconds 60` after 70 s it is applied:
   the old provider is passive, still in the JWKS. The old token still gets 200 and a fresh token still carries the new kid.
5. Left as is: new key active, old key passive. `disable` and `delete` were not run on the lab; their rules are unit-tested only.

### Rotating a PII key encryption key (KEK) (W3)
1. Put the new key first and keep every older id behind it: `APP_PII_KEKS="k2:...,k1:..."` (local), or
   `APP_PII_KMS_KEYS="kms2:alias/pii-v2,kms1:..."` plus `APP_PII_LEGACY_KEKS="k1:..."` (KMS provider, local keys kept for
   reading). Ids must be unique across both lists; the API refuses to start otherwise. Deploy.
2. Dry run in the API image: `python scripts/ops/rewrap_pii.py` prints token counts per key id and changes nothing.
3. `python scripts/ops/rewrap_pii.py --apply`: batched, resumable (`--after-id`, `--max-rows`), safe to repeat. Only
   data keys are re-wrapped; no value is decrypted. Each run is recorded in the audit trail as `pii_rewrap`.
4. When a full run lists the old id in `safe_to_remove`, remove it from the configuration and deploy. Never remove an
   id that still appears in `tokens_after` (those rows become unreadable: the lab lost 27 rows on `k1` this way).
5. Destroy the old key material only after the backup retention of databases written under it has expired.

### Rotating the citizen-id HMAC key (W3)
Apply migration 008, set `APP_PII_HMAC_KEY="h2:<new b64>,h1:<old b64>"` and deploy: new rows get `h2:<digest>` and
lookups try both keys. Run `rewrap_pii.py --apply --recompute-hmac`; when `safe_to_remove_hmac` lists `h1`, drop it.
`owner_tag` uses the oldest key, so uploaded objects must be re-keyed before `h1` is dropped (open item).

### Nonce budget (W3, O3)
Local KEK wraps use random 96-bit nonces, so each key is limited to 2^32 wraps (SP 800-38D). `identity.crypto.WRAP_COUNTER`
counts wraps per KEK id in each process without a database write; it logs `kek_wrap_count` every 1M and
`kek_wrap_count_high` from 2^28. Sum it across pods and restarts and rotate a KEK well before 2^30 in total. KMS wraps
are exempt. Emulator-KMS data is disposable (P0): reset it rather than re-wrap it.


## Offline backup of the PII keys (O1)

What: `APP_PII_KEKS` and `APP_PII_HMAC_KEY` from Secret `api-gateway/api-secrets`, plus any `--extra NAME=FILE` (the etcd
EncryptionConfiguration of O7 goes here). Procedure and drill: [key-backup-restore runbook](../runbooks/key-backup-restore.md).
Format `CRS-KEYBACKUP-1`: AES-256-CBC (PBKDF2, 200000 rounds) with a random key, HMAC-SHA256 over iv and ciphertext (encrypt then
MAC, checked before decrypting), both keys wrapped to the recipient RSA public key with OAEP SHA-256. `age` is not installed
on the lab, so `openssl` is used. The script never sees the private key and nobody types a passphrase. Output and manifest
are mode 600; the manifest lists key ids, `created_at`, the sha256 of the ciphertext and the sha256 of the recipient key (no secrets).
Not covered: KMS keys (`kms1`): their custody is the KMS (emulator on the lab, AWS KMS in the cloud).

## Keys as read-only files (O2)

`core.config.Settings` reads `APP_PII_KEKS_FILE`, `APP_PII_HMAC_KEY_FILE` and `APP_PII_LEGACY_KEKS_FILE` (a path). The file wins
over the plain variable; a trailing newline is dropped; a missing or empty file stops the start. The plain variable stays as a dev
fallback (`.env`, local stack) and logs one warning per variable, never the value. The API Deployment mounts Secret `api-secrets`
(only the two key entries) at `/var/run/crs-keys`, `defaultMode: 0400`, `readOnly`, with `fsGroup: 10001` so the non-root user can
read it (the kubelet makes the files root:10001, group-readable). `api-secrets` is no longer an `envFrom`: the other keys
(`OPS_DB_PASSWORD`, `MINIO_*`) are explicit `secretKeyRef` entries, so the key entries are not in `kubectl describe pod` or
`/proc/<pid>/environ`. A rotated Secret reaches the file within about a minute, but the settings are read once at start, so a
rotation still ends with a rollout. The decision recorder and the consumers never read the KEKs or the HMAC key.

## Etcd encryption at rest (O7)

`make k8s-etcd-encryption` (`scripts/security/etcd_encryption.sh`, run on the lab host): key ring in
`~/crs-keys-store/etcd-encryption.keys` (mode 600, directory 700, `name base64` per line, first writes, never printed);
EncryptionConfiguration (`aescbc` then `identity`) copied into the node at `/var/lib/minikube/certs/encryption-config.yaml`
(mode 600); `--encryption-provider-config` added to the kube-apiserver manifest and the same entry written to the profile as
`apiserver.encryption-provider-config` extra-config, so `make k8s-up` (`minikube start`) keeps it. The API server restarts only
when the config or the flag changed (the target is idempotent); then every Secret is rewritten
(`kubectl get secrets -A -o json | kubectl replace -f -`) and `etcdctl get` must show the `k8s:enc:aescbc:v1:<key name>` prefix.
Note: aescbc is not authenticated and the key lives next to the API server; a KMS provider is the cloud answer (W8).
Backup: the key ring file goes into the offline backup of O1 (`backup_keys.sh --recipient ... --extra etcd-encryption=~/crs-keys-store/etcd-encryption.keys`).
Without it a restored etcd snapshot cannot be read. Rotation: `make k8s-etcd-encryption-rotate` puts a new key first and keeps
the old ones for reading, restarts the API server and rewrites all Secrets; then delete the old line from the key file, run
`make k8s-etcd-encryption` again (rewrites with the new key only) and take a fresh backup. A fresh cluster needs the target
run once after `make k8s-up`.

## Audit events for key operations (O4)

`services/loan-api/src/audit/key_events.py` builds the events; the sanitizer allow-list keeps only key ids, step, realm, counts
and the ciphertext digest, and the builder refuses an id that looks like key material (long, or containing `:` or `=`).

| Action | Written by | Details |
|---|---|---|
| `pii_rewrap` | `scripts/ops/rewrap_pii.py` | KEK ids seen before and after, counts, mode (dry-run or apply) |
| `hmac_key_version_change` | `rewrap_pii.py --recompute-hmac` when rows moved | HMAC ids before and after, number recomputed |
| `signing_key_rotation` | `rotate_signing_key.py` (every applied or refused step) | realm, step, key ids (Keycloak `kid`) |
| `key_backup`, `key_restore_drill` | `backup_keys.sh`, `restore_drill.sh` through `emit_key_audit.py` in the API pod | key ids, ciphertext sha256, drill counts |

Actor: `ops:<operator>` or `service:signing-key-rotation`. A new HMAC key version takes effect when the new keyring is
deployed; the trail records it when `rewrap_pii.py --recompute-hmac` moves rows (the deploy itself is in git history).
Keycloak admin events: staff and customers realm files declare them; the master realm is not managed by the repo, so
`make k8s-keycloak-master-events` (idempotent, kcadm in the pod) turns on `eventsEnabled`, `adminEventsEnabled` and
`adminEventsDetailsEnabled` for master, customers and staff. They go to the Keycloak log (`jboss-logging`).

## Scheduled token signing rotation (O5)

`services/loan-api/deploy/key-rotation/`: CronJob `signing-key-rotation` in `api-gateway`, schedule `0 3 1 1,7 *`, **suspended**.
Why suspended: the lab Keycloak is a test deployment and a rotation leaves a second active key that an operator must finish
(`passivate` after 8 h, then `disable`, then `delete`); unattended `add` alone would stack keys. Un-suspend with
`kubectl -n api-gateway patch cronjob signing-key-rotation -p '{"spec":{"suspend":false}}'`. Install with
`make k8s-signing-key-rotation` (copies `identity/keycloak-admin` to `api-gateway/keycloak-rotation-admin`, applies the directory).
The job uses the REST backend of the script (the script text is rendered into a ConfigMap by
`scripts/security/render_rotation_configmap.py`, checked by a test), reads the admin login and the audit writer URL from
read-only Secret files (mode 0440 with `fsGroup`, since the pod is not root), and writes one `signing_key_rotation` event per realm.
Lab check 2026-12-03: one-off Jobs from the CronJob ran `status` and a refused `passivate` against both realms through the
REST backend, and the refused steps are in the audit trail (ids 91140, 91141).

## Where keys are protected, and where they are not

| Requirement (SP 800-57 section 6.2.2.3, p. 67; quoted from the NotebookLM answer) | State |
|---|---|
| Secret keys in storage are encrypted with an approved algorithm in a FIPS 140 validated module, or physically protected | **Gap in the lab.** Secrets sit base64-encoded in etcd (Kubernetes documents this default). The PII values are encrypted by our code with AES-GCM (approved algorithm, library not FIPS validated). Cloud: KMS for the KEKs and etcd |
| Keys do not appear in source, build artifacts or logs (OWASP) | Gitleaks scans the full history in CI ([gate](ci-security-gate.md)). Values come from the environment |
| Access to keys is least-privilege and audited (SP 800-57 sections 9.3, 9.4) | Partly. The Role `kafka-source-role` (`platform/ml/knative/kafka-rbac.yaml`) now grants `get` on the Secret `knative-kafka-auth` only; the earlier all-Secrets gap is fixed. No API-server audit of Secret reads yet (W7) |

## Break-glass

- Who: the repository owner (single operator in the lab). Cloud: two named roles, one approves, one executes.
- What: the Keycloak master-realm admin (Secret `keycloak-admin`) and cluster-admin through the local kubeconfig. Nothing else
  grants emergency access, and there is no shared account.
- How it is recorded: the operator writes a dated entry (who, why, what changed, when closed) in the incident record named in
  the [runbook](key-compromise-runbook.md). Keycloak admin events are on for the staff and customers realms (realm files) and for the master realm
  (`make k8s-keycloak-master-events`), and go to stdout.
- Backup of keys: the PII KEKs and the HMAC key exist in the operator's `.env` and in the cluster Secret. Losing both makes every
  stored identity unreadable. `scripts/security/backup_keys.sh` writes one file encrypted to an offline public key, and a restore
  drill proves it ([runbook](../runbooks/key-backup-restore.md), open item O1 done for the lab).

## Open items

| Id | Item | Workstream |
|---|---|---|
| O1 | Offline, encrypted backup of the PII KEKs and the HMAC key; restore drill: **done (lab)**: `scripts/security/backup_keys.sh`, `restore_drill.sh`, report `reports/drills/2026-12-03-key-restore.md`. Left: the user generates the real recipient key pair offline and runs the first real backup; the KMS key (`kms1`) is not in the backup | W3 |
| O2 | Move KEKs, HMAC key and client secrets from environment variables to read-only file mounts | Done for KEKs and HMAC key (API); client secrets of the portals still env, see "Keys as read-only files" |
| O3 | Wrap counter per KEK id (done as a log counter; an alert needs a metrics library) | W3, partly done |
| O4 | Audit events for key operations and the Keycloak master realm: **done**: events `pii_rewrap`, `hmac_key_version_change`, `signing_key_rotation`, `key_backup`, `key_restore_drill`; master realm admin events on (make step). Left: the Keycloak admin events go to the pod log, not to the E13 chain | W7 |
| O5 | Token signing key rotation script: built (W2). Schedule: **done**: suspended CronJob `signing-key-rotation` (add step, 1 January and 1 July) with a `signing_key_rotation` audit event. Left: the passivate, disable and delete steps are still run by an operator; the job logs in with a copy of the bootstrap admin (replace by a realm-management service account) | W2, W7 |
| O6 | Re-wrap job, versioned HMAC key (done: `rewrap_pii.py`, migration 008; real KMS not exercised) | W3, done |
| O7 | Etcd encryption at rest in the lab; FIPS validated KMS in the cloud | Lab done (aescbc, `make k8s-etcd-encryption`); FIPS KMS in the cloud still W8 |
| O8 | Distribute the internal CA bundle automatically (trust-manager or equivalent): today `auth-ca` is copied once by `scripts/lab/api_flow_identity.sh`, so when the root CA renews with a new key (every 2 years, `rotationPolicy: Always`) the API stops trusting the auth host until the copy is repeated | W1 follow-up |

## Sources

- NIST SP 800-57 Part 1 Rev. 5: cryptoperiod Table 1 (section 5.3.6), compromise of keys (5.5), protection of stored keys
  (6.2.2.3), key states (7), accountability and audit (9.3, 9.4). Quoted through a NotebookLM answer; pages not re-checked.
- OWASP Key Management Cheat Sheet (cryptoperiods and rotation, envelope encryption, the 2^32 AES-GCM limit) and OWASP Secrets
  Management Cheat Sheet (injection, auditing, break-glass, remediation).
- Kubernetes documentation, "Good practices for Kubernetes Secrets" (encryption at rest, least-privilege RBAC).
- Inference, not from a source: the HMAC and TLS-leaf cryptoperiods, the 497-day arithmetic (2^32 / 100 per second), and the
  statement that rotation of a pod's environment needs a restart.
