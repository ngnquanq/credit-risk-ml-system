# ruff: noqa: F821, E402
"""Runs inside the API pod (live KEKs). Opens a RESTORED copy of the operations database and prints counts only, never a value:

  - rows whose personal fields are not ciphertext tokens (must be 0: the backup holds no plaintext PII)
  - rows whose fields decrypt with the live key-encryption keys, per wrapping key id (all rows of a local KEK; at most
    `kms_sample` newest rows of a KMS key so the drill does not hammer the KMS), and whether the blind index matches
  - erased applicants: tombstones in the copy, tombstones that still carry a personal field (must be 0), tombstone count
    in the live database, and `erasure` events in the restored audit trail whose applicant is not erased in the copy
  - a digest of the identity table up to `max_id` in the copy and in the live database (equal when nothing changed since)

First stdin line: {"dsn": "postgresql+asyncpg://...@scratch/operations", "audit_dsn": "...", "kms_sample": 300, "max_id": N}; the rest is this file.
  kubectl exec -i deploy/api-service -- python -c 'import sys,json; cfg=json.loads(sys.stdin.readline()); exec(sys.stdin.read())' < ...
"""
import asyncio
import json
import sys

sys.path.insert(0, "/app")
from core.config import settings
from identity import build_pii_cipher
from identity.crypto import parse_keyring
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

FIELDS = (("full_name", "full_name_enc"), ("citizen_id", "citizen_id_enc"), ("phone", "phone_enc"))
DIGEST = ("SELECT count(*), coalesce(md5(string_agg(concat_ws('|', id, customer_ref, citizen_id_hmac, full_name_enc, citizen_id_enc, "
          "phone_enc, key_id, erased_at), ',' ORDER BY id)), '') FROM applicant_identity WHERE id <= :m")


async def main():
    cipher = build_pii_cipher(settings)
    local_ids = set(parse_keyring(settings.pii_keks.get_secret_value()))
    scratch = create_async_engine(cfg["dsn"])
    live = create_async_engine(settings.database_url)
    audit = create_async_engine(cfg["audit_dsn"])
    out = {"by_key": {}}
    async with scratch.connect() as conn:
        out["plaintext_rows"] = (await conn.execute(text(
            "SELECT count(*) FROM applicant_identity WHERE erased_at IS NULL AND (full_name_enc !~ '^v1[.]' "
            "OR citizen_id_enc !~ '^v1[.]' OR phone_enc !~ '^v1[.]')"))).scalar_one()
        keys = [k for k, in (await conn.execute(text(
            "SELECT DISTINCT key_id FROM applicant_identity WHERE key_id IS NOT NULL ORDER BY 1"))).all()]
        for kid in keys:
            limit = 10**9 if kid in local_ids else cfg["kms_sample"]
            o = out["by_key"][kid] = {"rows": 0, "fields_decrypted": 0, "fields_failed": 0, "hmac_match": 0, "hmac_mismatch": 0}
            rows = await conn.execute(text(
                "SELECT citizen_id_hmac, full_name_enc, citizen_id_enc, phone_enc FROM applicant_identity "
                "WHERE key_id = :k ORDER BY id DESC LIMIT :n"), {"k": kid, "n": limit})
            for r in rows:
                o["rows"] += 1
                plain = {}
                for fld, tok in zip((f for f, _ in FIELDS), (r.full_name_enc, r.citizen_id_enc, r.phone_enc)):
                    try:
                        plain[fld] = await asyncio.to_thread(cipher.decrypt, fld, tok)
                        o["fields_decrypted"] += 1
                    except Exception:
                        o["fields_failed"] += 1
                if "citizen_id" in plain:
                    o["hmac_match" if r.citizen_id_hmac in cipher.citizen_id_hmacs(plain["citizen_id"]) else "hmac_mismatch"] += 1
        out["erased_in_copy"] = (await conn.execute(text("SELECT count(*) FROM applicant_identity WHERE erased_at IS NOT NULL"))).scalar_one()
        out["erased_with_personal_data"] = (await conn.execute(text(
            "SELECT count(*) FROM applicant_identity WHERE erased_at IS NOT NULL AND (full_name_enc IS NOT NULL OR citizen_id_enc IS NOT NULL "
            "OR phone_enc IS NOT NULL OR citizen_id_hmac IS NOT NULL OR key_id IS NOT NULL)"))).scalar_one()
        copy_digest = (await conn.execute(text(DIGEST), {"m": cfg["max_id"]})).one()
        erased_ids = {r[0] for r in (await conn.execute(text(
            "SELECT a.public_id::text FROM applicant_identity i JOIN loan_applications a ON a.sk_id_curr = i.customer_ref WHERE i.erased_at IS NOT NULL"))).all()}
    async with live.connect() as conn:
        out["erased_in_live"] = (await conn.execute(text("SELECT count(*) FROM applicant_identity WHERE erased_at IS NOT NULL"))).scalar_one()
        live_digest = (await conn.execute(text(DIGEST), {"m": cfg["max_id"]})).one()
    async with audit.connect() as conn:
        events = {r[0] for r in (await conn.execute(text(
            "SELECT DISTINCT resource_id FROM audit_event WHERE action = 'erasure' AND outcome = 'allowed'"))).all()}
    out["erasure_events"] = len(events)
    out["erasure_events_not_applied_in_copy"] = len(events - erased_ids)
    out["identity_rows_to_max_id"] = {"copy": copy_digest[0], "live": live_digest[0]}
    out["identity_digest_equal"] = copy_digest == live_digest
    for e in (scratch, live, audit):
        await e.dispose()
    print(json.dumps(out, sort_keys=True))


asyncio.run(main())
