"""Right to erasure by crypto-shredding (ADR-0027)."""

from datetime import date

import pytest
from identity.repository import IdentityRepository
from infrastructure.persistence.models.sqlalchemy_models import (
    ApplicantIdentity,
    ApplicationStatusLog,
    CaseNote,
    LoanApplication,
)
from sqlalchemy import select

NAME, CITIZEN_ID, PHONE = "Lê Quyền Xoá", "036195009876", "0912345678"


@pytest.fixture
def deleted_objects(test_app):
    deleted: list[str] = []

    async def delete(key):
        deleted.append(key)

    test_app.state.document_store.delete = delete
    return deleted


async def _make(db_session, test_app, final="approved", with_decision=True):
    ref = await IdentityRepository(db_session, test_app.state.cipher).resolve_or_create(NAME, CITIZEN_ID, PHONE)
    row = LoanApplication(
        sk_id_curr=ref, birth_date=date(1995, 4, 2), amt_income_total=180_000_000, amt_credit=40_000_000,
        name_income_type="Working", name_education_type="Higher education", name_family_status="Married",
        name_housing_type="House / apartment", channel="self", applicant_sub="cust-1", created_by_sub="cust-1",
        document_id_2="loan-documents/2/a.png", document_id_15="loan-documents/15/b.png")
    db_session.add(row)
    db_session.add(ApplicationStatusLog(sk_id_curr=ref, status="approved" if with_decision else "manual_review",
                                        created_by="decision-recorder",
                                        event_metadata={"reason_codes": ["INCOME_OK"], "score": 0.04}))
    if with_decision and final == "rejected":
        db_session.add(ApplicationStatusLog(sk_id_curr=ref, status="rejected", created_by="uw-1",
                                            event_metadata={"note": "called 0912345678", "reason_code": "X_Y"}))
    db_session.add(CaseNote(sk_id_curr=ref, kind="note", text="phoned the customer on 0912345678", author_sub="off-1"))
    await db_session.commit()
    return ref, str(row.public_id)


BODY = {"reason": "Subject request DSR-0042", "confirm": True}


async def test_admin_erases_and_nothing_decryptable_remains(api_client, act_as, test_app, db_session, audit,
                                                            deleted_objects):
    ref, pid = await _make(db_session, test_app)
    act_as("ad-1", "staff", {"admin"})
    resp = await api_client.post(f"/api/v1/applications/{pid}/erasure", json=BODY)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"application_id": pid, "erased": True, "already_erased": False,
                           "documents_deleted": 2, "notes_redacted": 1}
    assert sorted(deleted_objects) == ["loan-documents/15/b.png", "loan-documents/2/a.png"]
    db_session.expire_all()
    row = (await db_session.execute(select(ApplicantIdentity))).scalar_one()
    assert row.customer_ref == ref and row.erased_at is not None and row.erased_by == "ad-1"
    for col in ("citizen_id_hmac", "full_name_enc", "citizen_id_enc", "phone_enc", "citizen_id_last3",
                "phone_last3", "key_id"):
        assert getattr(row, col) is None
    repo = IdentityRepository(db_session, test_app.state.cipher)
    assert await repo.reveal(ref) is None and await repo.masked(ref) is None
    assert await repo.customer_ref_for(CITIZEN_ID) is None  # the blind index is gone too
    note = (await db_session.execute(select(CaseNote))).scalar_one()
    assert note.text == "[erased]"
    event = [e for e in audit.events if e["action"] == "erasure"][-1]
    assert event["outcome"] == "allowed" and event["resource_id"] == pid
    assert not any(s in str(audit.events) for s in (NAME, CITIZEN_ID, PHONE))


async def test_decisions_and_scores_stay_reportable(api_client, act_as, test_app, db_session, deleted_objects):
    ref, pid = await _make(db_session, test_app, final="rejected")
    act_as("ad-1", "staff", {"admin"})
    assert (await api_client.post(f"/api/v1/applications/{pid}/erasure", json=BODY)).status_code == 200
    db_session.expire_all()
    rows = (await db_session.execute(select(ApplicationStatusLog).order_by(ApplicationStatusLog.id))).scalars().all()
    assert [r.status for r in rows] == ["approved", "rejected"]
    assert rows[0].event_metadata == {"reason_codes": ["INCOME_OK"], "score": 0.04}
    assert rows[1].event_metadata == {"note": "[erased]", "reason_code": "X_Y"}
    kept = (await db_session.execute(select(LoanApplication))).scalar_one()
    assert str(kept.public_id) == pid and float(kept.amt_credit) == 40_000_000


async def test_erasure_is_idempotent(api_client, act_as, test_app, db_session, deleted_objects):
    _, pid = await _make(db_session, test_app)
    act_as("ad-1", "staff", {"admin"})
    await api_client.post(f"/api/v1/applications/{pid}/erasure", json=BODY)
    again = await api_client.post(f"/api/v1/applications/{pid}/erasure", json=BODY)
    assert again.status_code == 200 and again.json()["already_erased"] is True
    assert again.json()["documents_deleted"] == 0 and len(deleted_objects) == 2


async def test_applicant_portal_shows_erased_instead_of_failing(api_client, act_as, test_app, db_session,
                                                                deleted_objects):
    _, pid = await _make(db_session, test_app)
    act_as("cust-1", "customers", {"applicant"})
    before = (await api_client.get(f"/api/v1/applications/{pid}")).json()
    assert before["erased"] is False and before["applicant"]["full_name"] == NAME and before["documents"]
    act_as("ad-1", "staff", {"admin"})
    await api_client.post(f"/api/v1/applications/{pid}/erasure", json=BODY)
    act_as("cust-1", "customers", {"applicant"})
    resp = await api_client.get(f"/api/v1/applications/{pid}")
    assert resp.status_code == 200
    after = resp.json()
    assert after["erased"] is True and after["applicant"] is None and after["documents"] == []
    assert NAME not in resp.text and CITIZEN_ID not in resp.text


async def test_refused_while_the_application_is_open(api_client, act_as, test_app, db_session, audit, deleted_objects):
    ref, pid = await _make(db_session, test_app, with_decision=False)
    act_as("ad-1", "staff", {"admin"})
    resp = await api_client.post(f"/api/v1/applications/{pid}/erasure", json=BODY)
    assert resp.status_code == 409 and resp.json()["detail"]["error"] == "application_open"
    assert deleted_objects == []
    db_session.expire_all()
    assert (await db_session.execute(select(ApplicantIdentity))).scalar_one().erased_at is None
    assert [e for e in audit.events if e["action"] == "erasure"][-1]["outcome"] == "denied"


@pytest.mark.parametrize("who", [
    ("au-1", "staff", {"auditor"}, None),
    ("rm-1", "staff", {"risk_manager"}, None),
    ("uw-1", "staff", {"senior_underwriter"}, None),
    ("off-1", "staff", {"loan_officer"}, "HN01"),
    ("cust-1", "customers", {"applicant"}, None),
])
async def test_only_an_admin_may_erase(api_client, act_as, test_app, db_session, deleted_objects, who):
    _, pid = await _make(db_session, test_app)
    act_as(*who)
    assert (await api_client.post(f"/api/v1/applications/{pid}/erasure", json=BODY)).status_code == 403
    db_session.expire_all()
    assert (await db_session.execute(select(ApplicantIdentity))).scalar_one().erased_at is None


async def test_needs_confirmation_and_a_reason(api_client, act_as, test_app, db_session, deleted_objects):
    _, pid = await _make(db_session, test_app)
    act_as("ad-1", "staff", {"admin"})
    assert (await api_client.post(f"/api/v1/applications/{pid}/erasure",
                                  json={"reason": "Subject request DSR-0042", "confirm": False})).status_code == 422
    assert (await api_client.post(f"/api/v1/applications/{pid}/erasure",
                                  json={"reason": "x", "confirm": True})).status_code == 422
    assert (await api_client.post("/api/v1/applications/not-a-uuid/erasure", json=BODY)).status_code == 404


async def test_storage_failure_changes_nothing_and_can_be_retried(api_client, act_as, test_app, db_session, audit):
    ref, pid = await _make(db_session, test_app)

    async def broken(key):
        raise RuntimeError("storage down")

    test_app.state.document_store.delete = broken
    act_as("ad-1", "staff", {"admin"})
    assert (await api_client.post(f"/api/v1/applications/{pid}/erasure", json=BODY)).status_code == 503
    db_session.expire_all()
    assert (await IdentityRepository(db_session, test_app.state.cipher).reveal(ref))["phone"] == PHONE
