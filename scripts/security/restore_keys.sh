#!/usr/bin/env bash
# Restore a CRS-KEYBACKUP-1 file made by backup_keys.sh into a mode-700 directory (one mode-600 file per entry, named after
# the entry; values are the decoded Secret values). Nothing is printed except entry names.
#   scripts/security/restore_keys.sh --in FILE --private-key PRIVATE.pem --out DIR
# The private key is read by openssl only; if it is encrypted, openssl asks for its passphrase on the terminal.
set -euo pipefail
umask 077
IN=""; KEY=""; OUT=""
while [ $# -gt 0 ]; do
  case "$1" in --in) IN="$2"; shift 2;; --private-key) KEY="$2"; shift 2;; --out) OUT="$2"; shift 2;; *) echo "unknown argument $1" >&2; exit 2;; esac
done
[ -r "$IN" ] && [ -r "$KEY" ] && [ -n "$OUT" ] || { echo "usage: restore_keys.sh --in FILE --private-key PEM --out DIR" >&2; exit 2; }
[ ! -e "$OUT" ] || { echo "refusing to use existing $OUT" >&2; exit 2; }
[ "$(head -1 "$IN")" = "CRS-KEYBACKUP-1" ] || { echo "not a CRS-KEYBACKUP-1 file" >&2; exit 2; }
T="$(mktemp -d)"; chmod 700 "$T"; trap 'rm -rf "$T"' EXIT
field() { grep "^$1: " "$IN" | head -1 | cut -d' ' -f2-; }
IV="$(field iv)"; MAC="$(field mac)"
field wrapped-keys | openssl base64 -d -A > "$T/keys.wrapped"
field ciphertext | openssl base64 -d -A > "$T/ct.bin"
openssl pkeyutl -decrypt -inkey "$KEY" -pkeyopt rsa_padding_mode:oaep -pkeyopt rsa_oaep_md:sha256 -in "$T/keys.wrapped" -out "$T/keys.txt"
[ "$(wc -c < "$T/keys.txt" | tr -d ' ')" = 128 ] || { echo "unwrapped key block has the wrong length" >&2; exit 1; }
head -c 64 "$T/keys.txt" > "$T/enc.key"; tail -c 64 "$T/keys.txt" > "$T/mac.key"
GOT="$( (printf '%s' "$IV" | xxd -r -p; cat "$T/ct.bin") | openssl dgst -sha256 -mac HMAC -macopt "hexkey:$(cat "$T/mac.key")" | awk '{print $NF}')"
[ "$GOT" = "$MAC" ] || { echo "MAC mismatch: the file was changed or the wrong private key was used" >&2; exit 1; }
openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass "file:$T/enc.key" -in "$T/ct.bin" -out "$T/payload"
mkdir -p "$OUT"; chmod 700 "$OUT"
while IFS=$'\t' read -r name b64; do
  [[ "$name" =~ ^[A-Za-z0-9_.-]+$ ]] || { echo "bad entry name" >&2; exit 1; }
  printf '%s' "$b64" | openssl base64 -d -A > "$OUT/$name"; chmod 600 "$OUT/$name"; echo "restored $name"
done < "$T/payload"
