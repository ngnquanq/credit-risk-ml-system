"""Run inside the API pod (stdin): erase ONE synthetic applicant through the application's own erasure service (ADR-0027),
so the restore drill can prove an erased applicant stays erased after a restore. Writes the same `erasure` audit event as
the route. Prints the public id, counts and nothing else. Idempotent: with --pick-existing it reports an already erased one.

  kubectl -n api-gateway exec -i deploy/api-service -- python - < scripts/lab/ops_db_drill_erase.py
"""
import asyncio
import json
import sys

sys.path.insert(0, "/app")
from audit.writer import AuditEvent  # noqa: E402
from core.database import AsyncSessionLocal  # noqa: E402
from entrypoints.api.dependencies import _audit_writer, _document_store  # noqa: E402
from erasure import erase_applicant  # noqa: E402
from infrastructure.persistence.models.sqlalchemy_models import LoanApplication  # noqa: E402
from sqlalchemy import text  # noqa: E402

ACTOR = "drill:ops-db-restore"
CANDIDATE = """
SELECT a.public_id FROM loan_applications a
JOIN applicant_identity i ON i.customer_ref = a.sk_id_curr AND i.erased_at IS NULL
WHERE (SELECT s.status FROM application_status_log s WHERE s.sk_id_curr = a.sk_id_curr ORDER BY s.id DESC LIMIT 1) IN ('approved', 'rejected')
  AND NOT EXISTS (SELECT 1 FROM review_lease l WHERE l.sk_id_curr = a.sk_id_curr)
ORDER BY a.created_at ASC LIMIT 1
"""


async def main() -> None:
    async with AsyncSessionLocal() as db:
        public_id = (await db.execute(text(CANDIDATE))).scalar_one_or_none()
        if public_id is None:
            print(json.dumps({"erased": None, "reason": "no decided applicant with an identity to erase"}))
            return
        from sqlalchemy import select
        row = (await db.execute(select(LoanApplication).where(LoanApplication.public_id == str(public_id)))).scalar_one()
        result = await erase_applicant(db, row, ACTOR, _document_store())
        await _audit_writer().record(AuditEvent(
            actor_sub=ACTOR, actor_realm="ops", actor_roles=("admin",), action="erasure", resource_type="application",
            resource_id=str(public_id), outcome="allowed",
            details={"already_erased": result.already_erased, "documents_deleted": result.documents_deleted,
                     "notes_redacted": result.notes_redacted, "drill": "ops-db-restore"}))
        print(json.dumps({"public_id": str(public_id), "documents_deleted": result.documents_deleted,
                          "notes_redacted": result.notes_redacted, "already_erased": result.already_erased}))


asyncio.run(main())
