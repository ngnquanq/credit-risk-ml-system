# ruff: noqa: F821, E702
"""Runs inside the API pod. First stdin line (config) is read by the caller; see restore_drill.sh."""
import asyncio
import json
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from core.config import settings
from identity import build_pii_cipher
async def main():
    # Local KEKs and the HMAC key come from the backup; the KMS provider (if the lab uses it) is the own cluster KMS.
    restored = settings.model_copy(update={"pii_keks": SecretStr(cfg["keks"]), "pii_hmac_key": SecretStr(cfg["hmac"])})
    cipher = build_pii_cipher(restored)
    engine = create_async_engine(settings.database_url)
    out = {}
    async with engine.connect() as conn:
        for kid, in (await conn.execute(text("SELECT DISTINCT key_id FROM applicant_identity WHERE key_id IS NOT NULL ORDER BY 1"))).all():
            o = out[kid] = {"rows": 0, "fields_decrypted": 0, "fields_failed": 0, "hmac_match": 0, "hmac_mismatch": 0}
            rows = await conn.execute(text("SELECT citizen_id_hmac, full_name_enc, citizen_id_enc, phone_enc FROM applicant_identity WHERE key_id = :k ORDER BY id DESC LIMIT :n"), {"k": kid, "n": cfg["sample"]})
            for r in rows:
                o["rows"] += 1
                plain = {}
                for fld, tok in (("full_name", r.full_name_enc), ("citizen_id", r.citizen_id_enc), ("phone", r.phone_enc)):
                    try:
                        plain[fld] = await asyncio.to_thread(cipher.decrypt, fld, tok); o["fields_decrypted"] += 1
                    except Exception:
                        o["fields_failed"] += 1
                if "citizen_id" in plain:
                    o["hmac_match" if r.citizen_id_hmac in cipher.citizen_id_hmacs(plain["citizen_id"]) else "hmac_mismatch"] += 1
    await engine.dispose()
    print(json.dumps(out, sort_keys=True))
asyncio.run(main())
