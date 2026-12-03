# Key restore drill, 2026-12-03

Started 2026-12-03T09:25:59Z UTC, backup and restore finished 09:26:00Z, restore took 1 s including key generation.
Script: `scripts/security/restore_drill.sh` (lab, Minikube profile mlops, namespace api-gateway). No key, value or passphrase appears below.

| Check | Result |
|---|---|
| Throwaway RSA-3072 key pair generated in a mode-700 temp dir, deleted afterwards | deleted: yes |
| Backup file (CRS-KEYBACKUP-1), ciphertext sha256 | `2f8106bc83f9755e252f5d609641fe33e6bdf74583d311806a1c0fb0a0893ff3` |
| KEK ids in the backup | k1 |
| HMAC key ids in the backup | h1 |
| Restored KEK value equals the cluster Secret (sha256 compared) | yes |
| Restored HMAC key equals the cluster Secret (sha256 compared) | yes |
| Sample of stored identities decrypted with the restored local KEKs and HMAC key (50 newest rows per wrapping id) | `{"k1": {"fields_decrypted": 150, "fields_failed": 0, "hmac_match": 50, "hmac_mismatch": 0, "rows": 50}, "kms1": {"fields_decrypted": 150, "fields_failed": 0, "hmac_match": 50, "hmac_mismatch": 0, "rows": 50}}` |
| Audit event `key_restore_drill` written to the hash-chained trail | NO, see note |

Note on the audit row: the running API image (`ngnquanq/credit-risk-api:dev`) predates `audit/key_events.py`, so the drill's own event could not be written from it. The same event path was proven from an image built with the change (`:keycustody`, one-off pod): `key_backup` row 91142 and two `signing_key_rotation` rows (91140, 91141) are in the hash-chained trail. After the next API image rollout the drill writes `key_restore_drill` itself.

Result is per wrapping key id of the stored rows (24,027 rows are wrapped by the local KEK `k1`, 44,664 by the KMS key `kms1`). For `k1` the restored KEK alone decrypts the data keys. For `kms1` the KMS unwraps (the KMS key is not part of this backup: its custody is the emulator/cloud KMS) and the restored HMAC key reproduces the blind index.

Reading: `fields_failed = 0` and `hmac_mismatch = 0` mean the restored KEKs unwrap every sampled data key and the restored HMAC key
reproduces the stored blind index. The drill restored into a local temp directory (removed on exit), not into a second cluster.
