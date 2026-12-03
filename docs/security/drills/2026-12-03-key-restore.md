# Key restore drill, 2026-12-03

Started 2026-12-03T09:45:53Z UTC, backup and restore finished 09:45:53Z, restore took 0 s including key generation.
Script: `scripts/security/restore_drill.sh` (lab, Minikube profile mlops, namespace api-gateway). No key, value or passphrase appears below.

| Check | Result |
|---|---|
| Throwaway RSA-3072 key pair generated in a mode-700 temp dir, deleted afterwards | deleted: yes |
| Backup file (CRS-KEYBACKUP-1), ciphertext sha256 | `906e85d748430932c2bba84bc7aae9c293bf7d31711e808b5e850f13faa17d96` |
| KEK ids in the backup | k1 |
| HMAC key ids in the backup | h1 |
| Restored KEK value equals the cluster Secret (sha256 compared) | yes |
| Restored HMAC key equals the cluster Secret (sha256 compared) | yes |
| Sample of stored identities decrypted with the restored local KEKs and HMAC key (50 newest rows per wrapping id) | `{"k1": {"fields_decrypted": 150, "fields_failed": 0, "hmac_match": 50, "hmac_mismatch": 0, "rows": 50}, "kms1": {"fields_decrypted": 150, "fields_failed": 0, "hmac_match": 50, "hmac_mismatch": 0, "rows": 50}}` |
| Audit event `key_restore_drill` written to the hash-chained trail | YES, row 91143 (action `key_restore_drill`, visible in `audit_trace`; ids and counts only) |

Note on the audit row: the first drill of 2026-12-03 ran before the API image carried `audit/key_events.py`, so its event could not be written (earlier rows from a one-off image: `key_backup` 91142, `signing_key_rotation` 91140 and 91141). This drill is the second run, after the API image was rebuilt and rolled (keys now mounted as files, see key-management.md O2), and wrote row 91143 itself.

Etcd encryption config: a second backup with `backup_keys.sh --extra etcd-encryption=<key ring file>` to a throwaway key pair only (the user's real recipient key does not exist yet) restored an etcd key ring byte-identical (`cmp`), and the drill pair was deleted. Manifest entries: `APP_PII_KEKS,APP_PII_HMAC_KEY,etcd-encryption`; ciphertext sha256 `a8443c60c44025c00462c6c9be178f1ba07b0367d773b51e47386c0ca348ec31`.

Result is per wrapping key id of the stored rows (24,027 rows are wrapped by the local KEK `k1`, 44,664 by the KMS key `kms1`). For `k1` the restored KEK alone decrypts the data keys. For `kms1` the KMS unwraps (the KMS key is not part of this backup: its custody is the emulator/cloud KMS) and the restored HMAC key reproduces the blind index.

Reading: `fields_failed = 0` and `hmac_mismatch = 0` mean the restored KEKs unwrap every sampled data key and the restored HMAC key
reproduces the stored blind index. The drill restored into a local temp directory (removed on exit), not into a second cluster.
