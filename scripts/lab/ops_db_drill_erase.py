"""Erase one explicitly targeted synthetic applicant through the application's erasure service (ADR-0027).

  kubectl -n api-gateway exec -i deploy/api-service -- python - --public-id <fixture-uuid> < scripts/lab/ops_db_drill_erase.py

The target must resolve to an internal customer reference prefixed ``SYNTHETIC-``.
No target is selected automatically. Prints the public id and erase counts only.
"""
import asyncio
import argparse
import json
import sys
from uuid import UUID

ACTOR = "drill:ops-db-restore"
ACTOR_REALM = "service"
ACTOR_ROLES = ("ops",)
SYNTHETIC_CUSTOMER_PREFIX = "SYNTHETIC-"


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--public-id", required=True, help="public UUID of the synthetic fixture applicant")
    args = parser.parse_args(argv)
    try:
        args.public_id = str(UUID(args.public_id))
    except ValueError:
        parser.error("--public-id must be a valid UUID")
    return args


async def erase_target(public_id: str) -> None:
    sys.path.insert(0, "/app")
    from audit.writer import AuditEvent
    from core.database import AsyncSessionLocal
    from entrypoints.api.dependencies import _audit_writer, _document_store
    from erasure import erase_applicant
    from infrastructure.persistence.models.sqlalchemy_models import LoanApplication
    from sqlalchemy import select, text

    async with AsyncSessionLocal() as db:
        row = (await db.execute(text("""
            SELECT a.public_id
            FROM loan_applications a
            JOIN applicant_identity i ON i.customer_ref = a.sk_id_curr
            WHERE a.public_id = :public_id
              AND a.sk_id_curr LIKE :synthetic_prefix
              AND (SELECT s.status FROM application_status_log s WHERE s.sk_id_curr = a.sk_id_curr
                   ORDER BY s.id DESC LIMIT 1) IN ('approved', 'rejected')
              AND NOT EXISTS (SELECT 1 FROM review_lease l WHERE l.sk_id_curr = a.sk_id_curr)
        """), {"public_id": public_id, "synthetic_prefix": f"{SYNTHETIC_CUSTOMER_PREFIX}%"})).scalar_one_or_none()
        if row is None:
            raise SystemExit("refusing erasure: target is missing, non-synthetic, or ineligible")
        row = (await db.execute(select(LoanApplication).where(LoanApplication.public_id == str(row)))).scalar_one()
        result = await erase_applicant(db, row, ACTOR, _document_store())
        await _audit_writer().record(AuditEvent(
            actor_sub=ACTOR, actor_realm=ACTOR_REALM, actor_roles=ACTOR_ROLES,
            action="erasure", resource_type="application",
            resource_id=str(public_id), outcome="allowed",
            details={"already_erased": result.already_erased, "documents_deleted": result.documents_deleted,
                     "notes_redacted": result.notes_redacted, "drill": "ops-db-restore"}))
        print(json.dumps({"public_id": str(public_id), "documents_deleted": result.documents_deleted,
                          "notes_redacted": result.notes_redacted, "already_erased": result.already_erased}))


def main(argv=None) -> None:
    args = parse_args(argv)
    asyncio.run(erase_target(args.public_id))


if __name__ == "__main__":
    main()
