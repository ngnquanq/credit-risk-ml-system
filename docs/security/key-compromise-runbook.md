# Key compromise runbook

What to do when a key, secret or certificate is lost, leaked or suspected leaked. One section per key type
([inventory](key-management.md)). Written 2026-11-28.

Every section follows SP 800-57 Part 1 Rev. 5 section 5.5 (compromise of keys; wording taken from a NotebookLM answer, page not
re-checked): **stop using the key** to protect new data, **revoke** it, **rotate** to a new key, **re-protect** the data and
sessions the old key covered, **destroy** the old key, **record** what happened. OWASP Secrets Management adds the order:
revoke first, create a new secret by an automated process where one exists, delete the old one at once.

Commands marked **not automated yet** are a procedure for the operator, not a script. They have not been run.

## Before anything else

1. Write the incident record: date and time, who found it, which key, how it was exposed, what is known about use. Keep it in
   `docs/incidents/` once that folder exists; until then, in the issue tracker. Do not paste the secret into it.
2. Decide the exposure window: from the earliest time the key could have been seen to now. Read the Keycloak and API logs for
   that window (the log stack is the ECK stack of E13).
3. Break-glass: the repository owner uses cluster-admin from the local kubeconfig and the Keycloak master-realm admin. Record the
   use in the incident record.

## R1. Internal CA key (`cert-manager/crs-internal-ca-root`)

Impact: anyone with the key can mint certificates for any name the clients trust: the Loan API trusts this CA for `AUTH_HOST`.

1. Stop: delete ClusterIssuer `crs-internal-ca` so nothing new is signed by it.
   `kubectl delete clusterissuer crs-internal-ca`
2. Revoke: cert-manager has no revocation list. Remove trust instead: delete Secret `api-gateway/auth-ca`, which the API reads as
   `SSL_CERT_FILE`, and restart the API so it trusts nothing signed by the old CA.
3. Rotate: new root key.
   `kubectl delete secret crs-internal-ca-root -n cert-manager` (cert-manager issues a new key and certificate), then
   `make -s k8s-certificates`.
4. Re-protect: every certificate signed by the old CA must be re-issued:
   `kubectl delete secret auth-tls -n identity` (cert-manager re-issues from the new CA), then
   `bash scripts/lab/api_flow_identity.sh up` to distribute the new CA certificate to the API.
5. Destroy: step 3 removed the old private key from the cluster. Delete any copy of the old Secret from backups.
6. Record: new root certificate serial and the date in the incident record.

Check: `openssl s_client -connect <ingress>:443 -servername <AUTH_HOST>` shows the new issuer serial; the API still returns 200 for a
valid token. Not automated yet: steps 1 to 4 run by hand.

## R2. Login host certificate (`identity/auth-tls`)

Impact: someone can impersonate the login page for the exposure window, until the certificate expires.

1. Stop and rotate: `kubectl delete secret auth-tls -n identity`. cert-manager issues a new key and certificate (a new key is
   made every time, `rotationPolicy: Always`). Lab result: new serial in under a minute, API unaffected because it trusts the CA.
2. Revoke: the old leaf stays valid until it expires (at most 90 days) because there is no revocation list. If that is too long,
   also run R1.
3. Destroy: the Secret deletion removes the old key. Record the old and new serial.

## R3. Keycloak token signing key (realms `staff`, `customers`)

Impact: an attacker can mint tokens that the API accepts, including staff tokens with any role, until the key is removed
from the JWKS.

Planned rotation (not a compromise): `scripts/ops/rotate_signing_key.py add`, then `passivate`, `disable`, `delete` in this
order, each a dry run until `--apply`, each refused when it is too early (see
[key management](key-management.md), section "Token signing key rotation"). Nothing logs users out and no API restart is needed.

Compromise: the script's waits protect a planned rotation, so they do not fit here. Use the script for `add` (and `status` to
check), then do the revoke in the admin console or with `kcadm`, because the script's
`disable` always waits:

1. Stop: in the realm, Realm settings, Keys, add a new `rsa-generated` provider with a higher priority, so new tokens use it.
2. Revoke: set the compromised provider to **disabled** (not passive) so its key leaves the JWKS and tokens signed with it fail.
   Passive is only for a planned rotation; for a compromise, disable at once. Each API pod keeps its cached JWKS for up to
   300 s, so tokens signed with the compromised key can still pass for that long; restart the API pods
   (`kubectl rollout restart deployment/api-service -n api-gateway`) to close the window at once.
3. Re-protect: end all sessions of the realm (Sessions, Sign out all active sessions) so every user logs in again with the
   new key. The API refetches the JWKS on an unknown `kid` and caches for 300 s, so it follows without a restart.
4. Destroy: delete the disabled provider after the incident record is complete.
5. Check: a token signed with the old key gets 401, a fresh token gets 200. Not yet exercised on the lab for the disable path;
   the lab run covered add and passivate only.

- **PII KEK suspected compromised (W3):** add a new active KEK, deploy, run `scripts/ops/rewrap_pii.py --apply`, then remove
  the compromised id once `safe_to_remove` lists it. Re-wrapping does not change the encrypted values, but whoever holds
  the old KEK and an old database backup can still unwrap the data keys in that backup: treat those backups as exposed
  until they expire or are destroyed. If the data keys themselves may have leaked, the values must be re-encrypted (a
  separate job, not built).
- **HMAC key compromised:** the digests allow offline guessing of citizen ids (12-digit space). Rotate as in
  key-management.md and recompute; a digest set that already left the database stays guessable, which drives the
  notification decision.
- **Emulator-KMS data (P0):** disposable; reset it instead of re-wrapping.

## R4. PII key-encryption key (`APP_PII_KEKS`)

Impact: with the KEK and database access, an attacker can unwrap every data key wrapped by that KEK and read the encrypted
fields of those rows. Nothing in the data store changes when the KEK leaks, so assume the encrypted columns are readable.

Not automated yet (W3 builds `scripts/ops/rewrap_pii.py`). Procedure:

1. Stop: generate a new KEK (32 random bytes, base64url) with a new id, prepend it to `APP_PII_KEKS` (`k3:<new>,k2:<old>`) and
   restart the API and the decision recorder. New values are now wrapped under `k3`.
2. Revoke / re-protect: re-wrap every stored token whose key id is the old one: unwrap the data key with the old KEK, wrap it with the new
   one, update the row. The data key does not change, so this alone is not enough if the **database** was also exposed: the
   attacker may already hold wrapped data keys together with the old KEK. In that case also re-encrypt the field values with
   new data keys (a decrypt and encrypt pass over `applicant_identity`) and tell the data-protection owner, because the
   plaintext may have been readable.
3. Destroy: when no row references the old id, remove it from the keyring, update the Secret, restart, and delete the offline copy.
4. Record: old and new key ids, row counts per id before and after.

## R5. HMAC blind-index key (`APP_PII_HMAC_KEY`)

Impact: with the key, an attacker who has the digest column can test guesses of citizen IDs offline (12 digits is a small space),
so the digests stop protecting the values. The encrypted fields are not affected.

Not automated yet (W3 adds versioned digests `h2:<digest>` and a recompute job). Until then: generate a new key, recompute every
`citizen_id_hmac` from the decrypted citizen ID in one transaction, switch the Secret, restart. Lookups fail between the
recompute and the restart, so do it in a maintenance window.

## R6. Keycloak admin password and OIDC client secrets

1. Stop and revoke: in Keycloak, set a new admin password (master realm), or regenerate the client secret (client, Credentials).
   Disable the user or client first if the exposure may be ongoing.
2. Rotate the Secret copies: `make -s k8s-identity-secrets` with the new values in the environment (`KEYCLOAK_ADMIN_PASSWORD`,
   `STAFF_PORTAL_CLIENT_SECRET`, `APPLICANT_PORTAL_CLIENT_SECRET`, `DECISION_RECORDER_CLIENT_SECRET`), then `make -s k8s-portals`
   for `portal-secrets`, and restart the portals and Keycloak.
3. Re-protect: end all sessions of the affected realm. Read the admin events (staff realm) for the exposure window.
4. Note: the realm import does not overwrite an existing realm, so the new client secret must also be set in the live client;
   changing the Secret alone is not enough.

## R7. Database passwords and object-store keys

Applies to `keycloak-db-credentials`, `api-secrets`, `db-secrets`, `cdc-db-secrets`, `audit-secrets`, `minio-root-credentials`,
`model-serving-minio-credentials` and the bucket users in the inventory.

1. Stop and revoke: change the password or key at the service first (`ALTER ROLE ... PASSWORD`, MinIO `mc admin user` or
   `mc admin accesskey`), so the old one stops working. Expect the dependent pods to fail until step 2.
2. Rotate: put the new value in the environment and run the target that creates the Secret (`make -s k8s-secrets`,
   `k8s-cdc`, `k8s-identity-secrets`, `k8s-model-buckets`), then restart the pods that read it (they read it at start).
3. Re-protect: read the database and MinIO access logs for the exposure window; for the audit database, run the audit chain
   verification job (E13) to prove no row was altered.
4. Destroy: remove the old value from the operator's `.env`, shell history and any ticket.

## R8. Leak found in git

1. Treat the secret as compromised and run the section for its type. Rewriting history does not un-leak it.
2. Remove it from the repository history only after the new secret is live, then re-run Gitleaks over the full history
   ([CI gate](ci-security-gate.md)).

## Cloud differences

The same steps apply, with the cloud's services doing steps that are manual here: KMS key versions replace the keyring edit in R4,
a secret manager rotates R6 and R7 on a schedule and pushes the value to pods, ACME or a managed private CA replaces R1 and R2,
and cloud audit logs replace reading pod logs. None of that is built; see ADR-0022.
