# Key backup and restore

Covers the PII key-encryption keys (`APP_PII_KEKS`) and the citizen-id HMAC key (`APP_PII_HMAC_KEY`). Losing both the cluster
Secret and every copy makes all stored identities unreadable; the HMAC key also drives the blind-index lookup. Inventory and
cryptoperiods: [key management](../security/key-management.md) (open item O1).

## One-time setup (the user, offline)

1. On a machine you trust, not the lab: `openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:4096 -out crs-key-recovery.pem`
   (protect it with a passphrase if you want; openssl asks for it only when you restore).
2. `openssl pkey -in crs-key-recovery.pem -pubout -out crs-key-recovery.pub.pem`.
3. Store `crs-key-recovery.pem` in the password manager. It never goes to the lab or the repository. Copy only the `.pub.pem` to the host that runs the backup.

## Back up (after every KEK or HMAC rotation, and before real data is stored)

```
make k8s-key-backup RECIPIENT=crs-key-recovery.pub.pem OUT=$HOME/key-backups/crs-keys-$(date -u +%Y%m%d).crskeys
```

Output: the encrypted file and `<file>.manifest.json` (mode 600). The command prints the key ids and the sha256 of the file.
It also records a `key_backup` event in the audit trail (key ids and digest only). Move the file and manifest to two places
that are not the cluster (password-manager attachment, offline disk). Add the etcd encryption config of O7 with
`--extra ENCRYPTION_CONFIG=<file>`; call the script directly: `bash scripts/security/backup_keys.sh --recipient ... --out ... --extra NAME=FILE`.

## Restore

```
bash scripts/security/restore_keys.sh --in crs-keys-YYYYMMDD.crskeys --private-key crs-key-recovery.pem --out ./restored
```

The MAC is verified before anything is decrypted: a changed file or the wrong key stops with "MAC mismatch". `restored/` (mode 700)
holds one mode-600 file per entry with the decoded Secret value. Put them back without printing them, then delete `restored/`:

```
kubectl -n api-gateway patch secret api-secrets --type merge \
  -p "{\"data\":{\"APP_PII_KEKS\":\"$(openssl base64 -A < restored/APP_PII_KEKS)\",\"APP_PII_HMAC_KEY\":\"$(openssl base64 -A < restored/APP_PII_HMAC_KEY)\"}}"
rm -rf restored
```

On the lab, External Secrets may overwrite a hand edit: fix the Secrets Manager entry (`crs/api-gateway/api-secrets`) and force-sync
instead (see the ESO note in the handoff). Then restart the API and consumers; they read the keys at start.

## Drill (lab, run after changes to the scripts or the key set)

```
make k8s-key-restore-drill      # or: bash scripts/security/restore_drill.sh --report-dir reports/drills
```

It generates a throwaway RSA-3072 pair in a mode-700 temp dir, backs up to it, restores into the same temp dir, compares the
restored values with the cluster's by sha256, decrypts a sample of stored identities in the API pod with the restored local
KEKs and HMAC key (counts only; rows wrapped by KMS use the cluster KMS and the restored HMAC key), deletes the pair and writes
`reports/drills/<UTC date>-key-restore.md`. The first report is `reports/drills/2026-12-03-key-restore.md`. The drill restores into a temp
directory, not a second cluster, and does not cover the KMS key.
