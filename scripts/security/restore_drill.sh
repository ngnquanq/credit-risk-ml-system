#!/usr/bin/env bash
# O1 restore drill (lab). Throwaway key pair -> backup -> restore into a local mode-700 temp dir -> prove the restored keys
# decrypt a sample of stored identities and that the HMAC lookup digest matches -> delete the drill key pair -> report.
# Prints counts and key ids only. Run on the lab host with kubectl access:
#   scripts/security/restore_drill.sh [--sample 50] [--report-dir reports/drills]
set -euo pipefail
umask 077
SAMPLE=50; REPORT_DIR="reports/drills"
while [ $# -gt 0 ]; do
  case "$1" in --sample) SAMPLE="$2"; shift 2;; --report-dir) REPORT_DIR="$2"; shift 2;; *) echo "unknown argument $1" >&2; exit 2;; esac
done
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NS="${KEY_NAMESPACE:-api-gateway}"
W="$(mktemp -d)"; chmod 700 "$W"
cleanup() { rm -rf "$W"; }; trap cleanup EXIT
START="$(date -u +%Y-%m-%dT%H:%M:%SZ)"; T0=$(date +%s)

openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out "$W/drill_private.pem" 2>/dev/null
openssl pkey -in "$W/drill_private.pem" -pubout -out "$W/drill_public.pem"
bash "$HERE/backup_keys.sh" --recipient "$W/drill_public.pem" --out "$W/drill.crskeys" --no-audit > "$W/backup.log"
SHA="$(openssl dgst -sha256 "$W/drill.crskeys" | awk '{print $NF}')"
KEK_IDS="$(sed -n 's/.*"kek_ids": "\([^"]*\)".*/\1/p' "$W/drill.crskeys.manifest.json")"
HMAC_IDS="$(sed -n 's/.*"hmac_ids": "\([^"]*\)".*/\1/p' "$W/drill.crskeys.manifest.json")"
bash "$HERE/restore_keys.sh" --in "$W/drill.crskeys" --private-key "$W/drill_private.pem" --out "$W/restored" > "$W/restore.log"
T1=$(date +%s)

# the restored values equal the cluster's (compared by digest, never printed)
same() { [ "$(openssl dgst -sha256 < "$W/restored/$1" | awk '{print $NF}')" = \
  "$(kubectl -n "$NS" get secret api-secrets -o "jsonpath={.data.$1}" | openssl base64 -d -A | openssl dgst -sha256 | awk '{print $NF}')" ]; }
same APP_PII_KEKS && KEKS_EQ=yes || KEKS_EQ=NO
same APP_PII_HMAC_KEY && HMAC_EQ=yes || HMAC_EQ=NO

# decrypt a sample with the RESTORED keys only: first stdin line is data, the rest is the program
RESULT="$( { printf '{"keks":"%s","hmac":"%s","sample":%s}\n' \
  "$(tr -d '\n' < "$W/restored/APP_PII_KEKS")" "$(tr -d '\n' < "$W/restored/APP_PII_HMAC_KEY")" "$SAMPLE"; cat "$HERE/drill_check.py"; } | kubectl -n "$NS" exec -i deploy/api-service -- python -c 'import sys,json; cfg=json.loads(sys.stdin.readline()); exec(sys.stdin.read())' )"
echo "$RESULT"

# audit event, then delete the drill pair (the EXIT trap removes the whole directory)
COUNTS="$RESULT"
kubectl -n "$NS" exec -i deploy/api-service -- env KEY_OPERATOR=drill python - key_restore_drill "$KEK_IDS,$HMAC_IDS" "$SHA" "$COUNTS" < "$HERE/emit_key_audit.py" \
  && AUDITED=yes || AUDITED=NO
rm -f "$W/drill_private.pem" "$W/drill_public.pem"
GONE=yes; [ -e "$W/drill_private.pem" ] && GONE=NO

mkdir -p "$REPORT_DIR"
DAY="$(date -u +%Y-%m-%d)"
cat > "$REPORT_DIR/$DAY-key-restore.md" <<MD
# Key restore drill, $DAY

Started $START UTC, backup and restore finished $(date -u -d @$T1 +%H:%M:%SZ 2>/dev/null || echo "$T1"), restore took $((T1 - T0)) s including key generation.
Script: \`scripts/security/restore_drill.sh\` (lab, Minikube profile mlops, namespace $NS). No key, value or passphrase appears below.

| Check | Result |
|---|---|
| Throwaway RSA-3072 key pair generated in a mode-700 temp dir, deleted afterwards | deleted: $GONE |
| Backup file (CRS-KEYBACKUP-1), ciphertext sha256 | \`$SHA\` |
| KEK ids in the backup | $KEK_IDS |
| HMAC key ids in the backup | $HMAC_IDS |
| Restored KEK value equals the cluster Secret (sha256 compared) | $KEKS_EQ |
| Restored HMAC key equals the cluster Secret (sha256 compared) | $HMAC_EQ |
| Sample of stored identities decrypted with the restored keys only | \`$RESULT\` |
| Audit event \`key_restore_drill\` written to the hash-chained trail | $AUDITED |

Reading: \`fields_failed = 0\` and \`hmac_mismatch = 0\` mean the restored KEKs unwrap every sampled data key and the restored HMAC key
reproduces the stored blind index. The drill restored into a local temp directory (removed on exit), not into a second cluster.
MD
echo "report: $REPORT_DIR/$DAY-key-restore.md"
[ "$KEKS_EQ$HMAC_EQ" = "yesyes" ]
