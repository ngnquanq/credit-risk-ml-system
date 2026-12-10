"""Seed one synthetic, explicitly addressable fixture for the ops erasure drill.

Run inside the API pod with the deployed settings and database credentials:

    kubectl -n api-gateway exec -i deploy/api-service -- python - < \
        scripts/lab/ops_db_seed_erasure_fixture.py

Prints the generated public UUID and synthetic customer reference as JSON. Pass that
exact public UUID to ``ops_db_drill_erase.py``; this script never erases data.
"""

from __future__ import annotations

import asyncio
import json
import sys
from uuid import uuid4


async def seed_fixture() -> None:
    # The helper is piped to Python from the operator's checkout, so use the same
    # application package root and deployed cipher configuration as the API.
    sys.path.insert(0, "/app")
    from core import settings
    from core.database import AsyncSessionLocal
    from identity import build_pii_cipher
    from sqlalchemy import text

    cipher = build_pii_cipher(settings)
    async with AsyncSessionLocal() as db:
        async with db.begin():
            # A per-run UUID scopes every fixture key. Derive fake, non-personal
            # identity values from it, and check the blind index before insertion.
            while True:
                fixture_uuid = uuid4()
                public_id = str(fixture_uuid)
                customer_ref = f"SYNTHETIC-ERASURE-{fixture_uuid}"
                citizen_id = f"{fixture_uuid.int % 1_000_000_000_000:012d}"
                phone = f"09{fixture_uuid.int % 100_000_000:08d}"
                citizen_hmac = cipher.citizen_id_hmac(citizen_id)
                collision = await db.execute(
                    text("""
                        SELECT EXISTS (
                            SELECT 1 FROM loan_applications
                            WHERE sk_id_curr = :customer_ref OR public_id = :public_id
                            UNION ALL
                            SELECT 1 FROM applicant_identity
                            WHERE customer_ref = :customer_ref OR citizen_id_hmac = :citizen_hmac
                        )
                    """),
                    {"customer_ref": customer_ref, "public_id": public_id,
                     "citizen_hmac": citizen_hmac},
                )
                if not collision.scalar_one():
                    break

            await db.execute(
                text("""
                    INSERT INTO loan_applications
                        (sk_id_curr, public_id, birth_date, amt_income_total, amt_credit, channel)
                    VALUES
                        (:customer_ref, :public_id, DATE '1990-01-01', 100000000, 20000000, 'staff')
                """),
                {"customer_ref": customer_ref, "public_id": public_id},
            )
            await db.execute(
                text("""
                    INSERT INTO applicant_identity
                        (customer_ref, citizen_id_hmac, full_name_enc, citizen_id_enc, phone_enc,
                         citizen_id_last3, phone_last3, key_id)
                    VALUES
                        (:customer_ref, :citizen_hmac, :name_enc, :citizen_enc, :phone_enc,
                         :citizen_last3, :phone_last3, :key_id)
                """),
                {
                    "customer_ref": customer_ref,
                    "citizen_hmac": citizen_hmac,
                    "name_enc": cipher.encrypt("full_name", "Synthetic Erasure Drill"),
                    "citizen_enc": cipher.encrypt("citizen_id", citizen_id),
                    "phone_enc": cipher.encrypt("phone", phone),
                    "citizen_last3": citizen_id[-3:],
                    "phone_last3": phone[-3:],
                    "key_id": cipher.active_key_id,
                },
            )
            await db.execute(
                text("""
                    INSERT INTO application_status_log (sk_id_curr, status, created_by)
                    VALUES (:customer_ref, 'approved', 'synthetic-erasure-fixture')
                """),
                {"customer_ref": customer_ref},
            )

    print(json.dumps({"public_id": public_id, "customer_ref": customer_ref}))


def main() -> None:
    asyncio.run(seed_fixture())


if __name__ == "__main__":
    main()
