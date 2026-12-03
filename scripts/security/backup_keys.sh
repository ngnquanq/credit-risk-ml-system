#!/usr/bin/env bash
# O1: offline, encrypted backup of the PII KEKs and the citizen-id HMAC key (plus optional extra files).
#
#   scripts/security/backup_keys.sh --recipient recipient_public.pem --out keys-YYYYMMDD.crskeys [--extra NAME=FILE]...
#
# Hybrid encryption with openssl only (age is not installed on the lab; no passphrase is typed by anyone):
#   * two random 32-byte keys are made in a mode-700 temp dir: one encrypts (AES-256-CBC), one authenticates (HMAC-SHA256);
#   * both are wrapped to the recipient RSA public key (OAEP, SHA-256); the private key is never seen by this script;
#   * output is ONE text file, mode 600: header, wrapped keys, iv, mac, ciphertext. A manifest (no secrets) goes next to it.
# The user keeps the matching private key offline (password manager). Restore: restore_keys.sh.
# Keys are read from Secret api-gateway/api-secrets (APP_PII_KEKS, APP_PII_HMAC_KEY). Nothing is printed except key ids.
set -euo pipefail
umask 077
NS="${KEY_NAMESPACE:-api-gateway}"; SECRET="${KEY_SECRET:-api-secrets}"
RECIPIENT=""; OUT=""; AUDIT=1; EXTRAS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --recipient) RECIPIENT="$2"; shift 2;;
    --out) OUT="$2"; shift 2;;
    --extra) EXTRAS+=("$2"); shift 2;;
    --no-audit) AUDIT=0; shift;;
    *) echo "unknown argument $1" >&2; exit 2;;
  esac
done
[ -r "$RECIPIENT" ] && [ -n "$OUT" ] || { echo "usage: backup_keys.sh --recipient PUBKEY.pem --out FILE [--extra NAME=FILE] [--no-audit]" >&2; exit 2; }
[ ! -e "$OUT" ] || { echo "refusing to overwrite $OUT" >&2; exit 2; }
grep -q "PRIVATE KEY" "$RECIPIENT" && { echo "that is a private key; give the PUBLIC key" >&2; exit 2; }
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
T="$(mktemp -d)"; chmod 700 "$T"; trap 'rm -rf "$T"' EXIT
openssl pkey -pubin -in "$RECIPIENT" -noout 2>/dev/null || { echo "not an RSA public key PEM" >&2; exit 2; }

# 1. payload: NAME<TAB>base64(value), one line per entry
: > "$T/payload"
for k in APP_PII_KEKS APP_PII_HMAC_KEY; do
  v="$(kubectl -n "$NS" get secret "$SECRET" -o "jsonpath={.data.$k}")"
  [ -n "$v" ] || { echo "key $k missing in $NS/$SECRET" >&2; exit 1; }
  printf '%s\t%s\n' "$k" "$v" >> "$T/payload"
done
for e in "${EXTRAS[@]+"${EXTRAS[@]}"}"; do
  n="${e%%=*}"; f="${e#*=}"; [ -r "$f" ] || { echo "extra file for $n not readable" >&2; exit 2; }
  printf '%s\t%s\n' "$n" "$(openssl base64 -A -in "$f")" >> "$T/payload"
done
ids() { openssl base64 -d -A <<<"$1" | tr ',' '\n' | cut -d: -f1 | sort | paste -sd, -; }
KEK_IDS="$(ids "$(awk -F'\t' '$1=="APP_PII_KEKS"{print $2}' "$T/payload")")"
HMAC_RAW="$(openssl base64 -d -A <<<"$(awk -F'\t' '$1=="APP_PII_HMAC_KEY"{print $2}' "$T/payload")")"
case "$HMAC_RAW" in *:*) HMAC_IDS="$(printf '%s' "$HMAC_RAW" | tr ',' '\n' | cut -d: -f1 | sort | paste -sd, -)";; *) HMAC_IDS="h1";; esac
unset HMAC_RAW

# 2. keys, encrypt, authenticate
openssl rand -hex 32 | tr -d '\n' > "$T/enc.key"; openssl rand -hex 32 | tr -d '\n' > "$T/mac.key"
cat "$T/enc.key" "$T/mac.key" > "$T/keys.txt"
openssl pkeyutl -encrypt -pubin -inkey "$RECIPIENT" -pkeyopt rsa_padding_mode:oaep -pkeyopt rsa_oaep_md:sha256 \
  -in "$T/keys.txt" -out "$T/keys.wrapped"
openssl rand 16 > "$T/iv.bin"; IV="$(od -An -tx1 "$T/iv.bin" | tr -d ' \n')"
openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -pass "file:$T/enc.key" -in "$T/payload" -out "$T/ct.bin"
# the mac key is the only value on argv, for the length of one openssl call, and only protects integrity
MAC="$(cat "$T/iv.bin" "$T/ct.bin" | openssl dgst -sha256 -mac HMAC -macopt "hexkey:$(cat "$T/mac.key")" | awk '{print $NF}')"

# 3. one file
{
  echo "CRS-KEYBACKUP-1"
  echo "cipher: aes-256-cbc+pbkdf2(200000)+hmac-sha256 ; wrap: rsa-oaep-sha256"
  echo "iv: $IV"
  echo "mac: $MAC"
  echo "wrapped-keys: $(openssl base64 -A -in "$T/keys.wrapped")"
  echo "ciphertext: $(openssl base64 -A -in "$T/ct.bin")"
} > "$OUT"
chmod 600 "$OUT"
SHA="$(openssl dgst -sha256 "$OUT" | awk '{print $NF}')"
FP="$(openssl pkey -pubin -in "$RECIPIENT" -outform DER | openssl dgst -sha256 | awk '{print $NF}')"
NOW="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
NAMES="$(cut -f1 "$T/payload" | paste -sd, -)"
cat > "$OUT.manifest.json" <<JSON
{"format": "CRS-KEYBACKUP-1", "created_at": "$NOW", "source": "$NS/$SECRET", "entries": "$NAMES",
 "kek_ids": "$KEK_IDS", "hmac_ids": "$HMAC_IDS", "ciphertext_sha256": "$SHA", "recipient_pubkey_sha256": "$FP"}
JSON
chmod 600 "$OUT.manifest.json"
echo "backup written: $OUT (sha256 $SHA); kek ids: $KEK_IDS; hmac ids: $HMAC_IDS"

# 4. audit trail (best effort: the API pod holds the audit writer URL; only ids and the digest go in)
if [ "$AUDIT" = 1 ]; then
  kubectl -n "$NS" exec -i deploy/api-service -- python - key_backup "$KEK_IDS,$HMAC_IDS" "$SHA" < "$HERE/emit_key_audit.py" \
    || echo "WARNING: audit event for the backup was not written" >&2
fi
