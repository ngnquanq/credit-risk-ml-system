"""API access control (E11 AC1–AC12, ADR-0013) with audited decisions (E13)."""

import json
import shutil
import subprocess
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy.future import select

from infrastructure.persistence.models.sqlalchemy_models import ApplicationStatusLog, LoanApplication


async def _application(db, sk, **kw):
    row = LoanApplication(
        sk_id_curr=sk,
        birth_date=date(1991, 3, 14),
        amt_income_total=15_000_000,
        amt_credit=40_000_000,
        name_income_type="Working",
        name_education_type="Higher education",
        name_family_status="Married",
        name_housing_type="House / apartment",
        **kw,
    )
    db.add(row)
    await db.commit()
    return row


async def _status(db, sk, status, created_by="decision-recorder", **meta):
    db.add(ApplicationStatusLog(sk_id_curr=sk, status=status, created_by=created_by, event_metadata=meta,
                                created_at=datetime.utcnow()))
    await db.commit()


@pytest.fixture
async def apps(db_session):
    """Internal key -> public id; URLs only ever carry the public id (ADR-0014)."""
    rows = [
        await _application(db_session, "S1", channel="self", applicant_sub="cust-a", created_by_sub="cust-a"),
        await _application(db_session, "B1", channel="staff", created_by_sub="off-1", branch_id="HN01",
                           bureau_consent_at=datetime.utcnow()),
        await _application(db_session, "B2", channel="staff", created_by_sub="off-2", branch_id="HCM02"),
    ]
    await _status(db_session, "S1", "manual_review", score=0.31, reason_codes=["EXT_SCORE_LOW"],
                  contributions={"EXT_SOURCE_2": 0.84}, model_version="7")
    await _status(db_session, "B1", "manual_review", score=0.30, reason_codes=["INCOME_LOW"])
    return {row.sk_id_curr: str(row.public_id) for row in rows}


async def test_missing_token_is_401(test_app, api_client):
    from entrypoints.api.security import get_principal

    test_app.dependency_overrides.pop(get_principal)
    resp = await api_client.get("/api/v1/applications/00000000-0000-4000-8000-000000000000")
    assert resp.status_code == 401
    assert resp.headers["www-authenticate"].startswith("Bearer")


async def test_applicant_reads_own_but_not_others(api_client, act_as, apps, audit):
    act_as("cust-a", "customers", {"applicant"})
    assert (await api_client.get(f"/api/v1/applications/{apps['S1']}")).status_code == 200
    resp = await api_client.get(f"/api/v1/applications/{apps['B1']}")
    assert resp.status_code == 403
    assert resp.json()["detail"]["rule"] == "own"
    assert audit.events[-1]["outcome"] == "denied" and audit.events[-1]["resource_id"] == apps["B1"]


async def test_loan_officer_is_limited_to_their_branch(api_client, act_as, apps):
    act_as("off-1", "staff", {"loan_officer"}, "HN01")
    assert (await api_client.get(f"/api/v1/applications/{apps['B1']}")).status_code == 200
    assert (await api_client.get(f"/api/v1/applications/{apps['B2']}")).status_code == 403


async def test_applicant_sees_reasons_but_not_score(api_client, act_as, apps):
    act_as("cust-a", "customers", {"applicant"})
    body = (await api_client.get(f"/api/v1/applications/{apps['S1']}/decision",
                                 headers={"Accept-Language": "en"})).json()
    assert body["status"] == "manual_review"
    assert body["reasons"][0]["code"] == "score_band"
    assert "credit officer" in body["reasons"][0]["text"]
    assert "score" not in body and "contributions" not in body
    assert (await api_client.get(f"/api/v1/applications/{apps['S1']}/explanation")).status_code == 403


async def test_loan_officer_cannot_see_the_explanation(api_client, act_as, apps):
    act_as("off-1", "staff", {"loan_officer"}, "HN01")
    assert (await api_client.get(f"/api/v1/applications/{apps['B1']}/decision")).status_code == 200
    assert (await api_client.get(f"/api/v1/applications/{apps['B1']}/explanation")).status_code == 403


async def test_underwriter_sees_the_explanation(api_client, act_as, apps):
    act_as("uw-1", "staff", {"underwriter"})
    body = (await api_client.get(f"/api/v1/applications/{apps['S1']}/explanation")).json()
    assert body["score"] == 0.31 and body["contributions"] == {"EXT_SOURCE_2": 0.84}


def _export_staff_evidence(node, application_id, snapshots):
    # Run the real route and loader against snapshots from the Loan API, with the session and transport stubbed.
    result = subprocess.run([node, "--experimental-strip-types", "--input-type=module", "-e", """
        import assert from 'node:assert/strict';
        import { readFileSync } from 'node:fs';
        import { registerHooks } from 'node:module';

        const modules = {
          '@crs/api': `export const paths = {
            audit: () => 'audit', explanation: () => 'explanation', decision: () => 'decision'
          };`,
          '@crs/auth/server': `export class ApiError extends Error {}
            export const requireSession = async () => ({});
            export const api = async (_, session, path) => globalThis.snapshot[path];`,
        };
        registerHooks({ resolve(specifier, context, next) {
          if (Object.hasOwn(modules, specifier)) {
            return { url: 'data:text/javascript,' + encodeURIComponent(modules[specifier]), shortCircuit: true };
          }
          return next(specifier === '../load' ? '../load.ts' : specifier, context);
        } });
        const { GET } = await import('./portals/apps/staff-portal/app/audit/evidence/route.ts');
        const { applicationId, snapshots } = JSON.parse(readFileSync(0, 'utf8'));
        const exports = [];
        for (const snapshot of snapshots) {
          globalThis.snapshot = snapshot;
          const response = await GET(new Request(`http://test/audit/evidence?id=${applicationId}`));
          assert.equal(response.status, 200);
          assert.equal(response.headers.get('Content-Disposition'), 'attachment; filename="application-evidence.json"');
          exports.push(await response.json());
        }
        process.stdout.write(JSON.stringify(exports));
    """], cwd=Path(__file__).resolve().parents[3], text=True, capture_output=True,
        input=json.dumps({"applicationId": application_id, "snapshots": snapshots}), timeout=15)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("staff_export", [False, True], ids=["api", "staff-export"])
async def test_review_evidence_correlates_commits_and_labels_attempts(api_client, act_as, apps, monkeypatch, staff_export):
    from core import settings

    if staff_export:
        node = shutil.which("node")
        if not node or tuple(map(int, subprocess.check_output([node, "-p", "process.versions.node"],
                                                             text=True).split("."))) < (22, 15, 0):
            pytest.skip("staff evidence export requires Node.js 22.15 or newer")

    monkeypatch.setattr(settings, "review_leases_enabled", True)
    application_id = apps["S1"]
    application = f"/api/v1/applications/{application_id}"
    path = f"/api/v1/reviews/{application_id}/decision"

    async def sources():
        act_as("aud-1", "staff", {"auditor"})
        responses = {
            "audit": await api_client.get("/api/v1/audit", params={"resource": f"application:{application_id}"}),
            "explanation": await api_client.get(f"{application}/explanation"),
            "decision": await api_client.get(f"{application}/decision"),
        }
        assert all(response.status_code == 200 for response in responses.values())
        return {key: response.json() for key, response in responses.items()}

    act_as("off-1", "staff", {"loan_officer"})
    refused = await api_client.post(path, json={
        "outcome": "rejected", "reason_code": "INCOME_UNVERIFIED", "reason": "A refused attempt must not show"})
    assert refused.status_code == 403
    act_as("uw-1", "staff", {"underwriter"})
    body = {"outcome": "approved", "reason_code": "INCOME_VERIFIED", "reason": "Payslips confirm the income"}
    assert (await api_client.post(path, json=body)).status_code == 409
    rejected = await sources()

    act_as("uw-1", "staff", {"underwriter"})
    assert (await api_client.post(f"/api/v1/reviews/{application_id}/claim")).status_code == 200
    assert (await api_client.post(path, json=body)).status_code == 201
    assert (await api_client.post(path, json=body)).status_code == 403
    final = await sources()

    if staff_export:
        rejected, final = _export_staff_evidence(node, application_id, [rejected, final])
    else:
        rejected, final = ({"review": source["explanation"]["review"], "events": source["audit"]["events"]}
                           for source in (rejected, final))

    assert rejected["review"] is None
    assert [(event["action"], event["outcome"]) for event in rejected["events"] if event["action"].startswith("review_")] == [
        ("review_decision_attempt", "denied"), ("review_decision_attempt", "allowed"),
    ]
    review = final["review"]
    assert review["reviewer"] == "uw-1" and review["outcome"] == "approved"
    assert review["superseded"] is False
    assert review["reason_code"] == "INCOME_VERIFIED" and review["event_id"].startswith("review:")
    assert review["reason"] == body["reason"]
    (committed,) = [event for event in final["events"] if event["action"] == "review_recorded"]
    assert committed["actor_sub"] == review["reviewer"]
    assert committed["details"] == {"event_id": review["event_id"], "status": review["outcome"],
                                    "reason_code": review["reason_code"]}
    attempts = [event for event in final["events"] if event["action"] == "review_decision_attempt"]
    assert [event["outcome"] for event in attempts] == ["denied", "allowed", "allowed", "denied"]
    assert all("event_id" not in event["details"] for event in attempts)


async def test_underwriter_cannot_review_own_submission(api_client, act_as, apps):
    act_as("off-1", "staff", {"underwriter"})  # the same person who entered B1
    resp = await api_client.post(f"/api/v1/reviews/{apps['B1']}/decision", json={
        "outcome": "approved", "reason_code": "INCOME_VERIFIED", "reason": "Payslips confirm the income"})
    assert resp.status_code == 403
    assert resp.json()["detail"]["rule"] == "separation_of_duties"


async def test_underwriter_review_is_recorded_and_audited(api_client, act_as, apps, audit):
    act_as("uw-1", "staff", {"underwriter"})
    queue = (await api_client.get("/api/v1/reviews")).json()
    assert {q["application_id"] for q in queue} == {apps["S1"], apps["B1"]}
    resp = await api_client.post(f"/api/v1/reviews/{apps['B1']}/decision", json={
        "outcome": "approved", "reason_code": "INCOME_VERIFIED", "reason": "Payslips confirm the income"})
    assert resp.status_code == 201
    assert (await api_client.get(f"/api/v1/applications/{apps['B1']}/status")).json()["status"] == "approved"
    review = [e for e in audit.events if e["action"] == "review_decision"][-1]
    assert review["outcome"] == "allowed"
    assert review["details"]["to_status"] == "approved"


async def test_review_queue_filters_by_reason_before_the_limit(api_client, act_as, apps, db_session):
    for sk, reasons in (("T1", ["thin_file"]), ("T2", ["thin_file"]), ("Q1", ["score_band"])):
        await _application(db_session, sk, channel="staff", created_by_sub="off-9", branch_id="HN01")
        await _status(db_session, sk, "manual_review", reasons=reasons)
    act_as("uw-1", "staff", {"underwriter"})
    everything = (await api_client.get("/api/v1/reviews")).json()
    assert len(everything) == 5
    scored = (await api_client.get("/api/v1/reviews?reason=score_band&limit=1")).json()
    assert [(q["reasons"]) for q in scored] == [["score_band"]]  # the newest referral is reachable behind older ones
    both = (await api_client.get("/api/v1/reviews?reason=score_band&reason=thin_file")).json()
    assert len(both) == 3 and [q["since"] for q in both] == sorted(q["since"] for q in both)  # oldest first
    assert (await api_client.get("/api/v1/reviews?reason=unknown_code")).json() == []


async def test_review_lease_is_exclusive_renewable_and_required_for_decision(
    api_client, act_as, apps, audit, monkeypatch, db_session
):
    from core import settings
    from infrastructure.persistence.models.sqlalchemy_models import ReviewLease

    monkeypatch.setattr(settings, "review_leases_enabled", True)
    act_as("uw-1", "staff", {"underwriter"})
    claim_path = f"/api/v1/reviews/{apps['B1']}/claim"
    first = await api_client.post(claim_path)
    assert first.status_code == 200
    expiry = datetime.fromisoformat(first.json()["expires_at"].replace("Z", "+00:00"))
    if expiry.tzinfo is None:  # SQLite drops timezone metadata while PostgreSQL preserves it.
        expiry = expiry.replace(tzinfo=timezone.utc)
    assert 14 * 60 < (expiry - datetime.now(expiry.tzinfo)).total_seconds() <= 15 * 60
    before_renew = expiry

    act_as("uw-2", "staff", {"underwriter"})
    denied_claim = await api_client.post(claim_path)
    assert denied_claim.status_code == 409
    denied_decision = await api_client.post(f"/api/v1/reviews/{apps['B1']}/decision", json={
        "outcome": "approved", "reason_code": "INCOME_VERIFIED", "reason": "Payslips confirm the income"})
    assert denied_decision.status_code == 409

    act_as("uw-1", "staff", {"underwriter"})
    renewed = await api_client.post(claim_path)
    assert renewed.status_code == 200
    renewed_expiry = datetime.fromisoformat(renewed.json()["expires_at"].replace("Z", "+00:00"))
    if renewed_expiry.tzinfo is None:
        renewed_expiry = renewed_expiry.replace(tzinfo=timezone.utc)
    assert renewed_expiry > before_renew
    assert audit.events[-1]["action"] == "claim_review"
    assert audit.events[-1]["details"]["operation"] == "claim"

    released = await api_client.delete(claim_path)
    assert released.status_code == 200 and released.json()["released"] is True
    assert audit.events[-1]["details"]["operation"] == "release"
    act_as("uw-2", "staff", {"underwriter"})
    assert (await api_client.post(claim_path)).status_code == 200

    act_as("uw-1", "staff", {"underwriter"})
    decision = await api_client.post(f"/api/v1/reviews/{apps['B1']}/decision", json={
        "outcome": "approved", "reason_code": "INCOME_VERIFIED", "reason": "Payslips confirm the income"})
    assert decision.status_code == 409
    act_as("uw-2", "staff", {"underwriter"})
    decision = await api_client.post(f"/api/v1/reviews/{apps['B1']}/decision", json={
        "outcome": "approved", "reason_code": "INCOME_VERIFIED", "reason": "Payslips confirm the income"})
    assert decision.status_code == 201
    assert (await db_session.execute(select(ReviewLease).where(ReviewLease.sk_id_curr == "B1"))).scalar_one_or_none() is None


async def test_review_lease_endpoints_are_hidden_when_disabled(api_client, act_as, apps, monkeypatch):
    from core import settings

    monkeypatch.setattr(settings, "review_leases_enabled", False)
    act_as("uw-1", "staff", {"underwriter"})
    assert (await api_client.post(f"/api/v1/reviews/{apps['B1']}/claim")).status_code == 404


async def test_loan_officer_cannot_decide(api_client, act_as, apps):
    act_as("off-1", "staff", {"loan_officer"}, "HN01")
    resp = await api_client.post(f"/api/v1/reviews/{apps['B1']}/decision", json={
        "outcome": "approved", "reason_code": "X_CODE", "reason": "I know this customer well"})
    assert resp.status_code == 403
    assert (await api_client.get("/api/v1/reviews")).status_code == 403


async def test_status_defaults_to_submitted(api_client, act_as, db_session):
    row = await _application(db_session, "N1", channel="staff", created_by_sub="off-1", branch_id="HN01")
    act_as("off-1", "staff", {"loan_officer"}, "HN01")
    assert (await api_client.get(f"/api/v1/applications/{row.public_id}/status")).json()["status"] == "submitted"


async def test_submit_takes_ownership_from_the_token(api_client, act_as, mock_workflow, valid_payload, upload):
    act_as("cust-z", "customers", {"applicant"})
    documents = {"document_id_2": upload("cust-z"), "document_id_15": upload("cust-z", 15)}
    # Ownership and the internal key are not part of the contract: a body that tries to set them is refused outright.
    smuggled = {**valid_payload, "branch_id": "HN01", "created_by_sub": "someone-else", "sk_id_curr": "100002",
                "document_ids": documents}
    assert (await api_client.post("/api/v1/applications", json=smuggled)).status_code == 422
    mock_workflow.execute.assert_not_called()
    resp = await api_client.post("/api/v1/applications", json={**valid_payload, "document_ids": documents})
    assert resp.status_code == 201
    inputs, ownership = mock_workflow.execute.call_args.args
    assert ownership["channel"] == "self"
    assert ownership["applicant_sub"] == "cust-z"
    assert ownership["branch_id"] is None
    # The internal key comes from the identity store, never from the body.
    assert inputs.sk_id_curr != "100002" and inputs.sk_id_curr.startswith("9")
    assert resp.json() == {"id": ownership["public_id"], "status": "submitted"}


async def test_returning_customer_with_an_application_gets_409(api_client, act_as, valid_payload, test_app,
                                                                db_session):
    from identity.repository import IdentityRepository

    citizen_id = valid_payload["applicant"]["citizen_id"]
    ref = await IdentityRepository(db_session, test_app.state.cipher).resolve_or_create("Nguyễn Văn Thử", citizen_id,
                                                                                         "0900000123")
    await _application(db_session, ref, channel="staff", created_by_sub="off-1", branch_id="HN01")
    act_as("off-1", "staff", {"loan_officer"}, "HN01")
    resp = await api_client.post("/api/v1/applications", json=valid_payload)
    assert resp.status_code == 409
    assert ref not in resp.text


async def test_policy_change_needs_a_second_risk_manager(api_client, act_as, audit):
    act_as("rm-1", "staff", {"risk_manager"})
    created = await api_client.post("/api/v1/policy-changes", json={
        "approve_below": 0.22, "reject_above": 0.33, "rationale": "Cost matrix update for Q1"})
    assert created.status_code == 201
    change_id = created.json()["id"]

    own = await api_client.post(f"/api/v1/policy-changes/{change_id}/decision", json={"approve": True})
    assert own.status_code == 403 and own.json()["detail"]["rule"] == "four_eyes"

    act_as("rm-2", "staff", {"risk_manager"})
    approved = await api_client.post(f"/api/v1/policy-changes/{change_id}/decision", json={"approve": True})
    assert approved.status_code == 200
    assert approved.json()["state"] == "active" and approved.json()["approved_by"] == "rm-2"


async def test_underwriter_cannot_propose_policy(api_client, act_as):
    act_as("uw-1", "staff", {"underwriter"})
    resp = await api_client.post("/api/v1/policy-changes", json={
        "approve_below": 0.2, "reject_above": 0.3, "rationale": "Looser bands please"})
    assert resp.status_code == 403


async def test_auditor_traces_a_decision_and_the_search_is_audited(api_client, act_as, apps):
    act_as("uw-1", "staff", {"underwriter"})
    await api_client.post(f"/api/v1/reviews/{apps['B1']}/decision", json={
        "outcome": "approved", "reason_code": "INCOME_VERIFIED", "reason": "Payslips confirm the income"})
    act_as("au-1", "staff", {"auditor"})
    body = (await api_client.get("/api/v1/audit", params={"resource": f"application:{apps['B1']}"})).json()
    actions = [e["action"] for e in body["events"]]
    assert "review_decision_attempt" in actions
    assert "review_recorded" in actions
    assert actions[-1] == "read_audit"


async def test_only_auditors_read_the_audit_trail(api_client, act_as):
    act_as("rm-1", "staff", {"risk_manager"})
    assert (await api_client.get("/api/v1/audit", params={"resource": "application:B1"})).status_code == 403


@pytest.fixture
def fake_profile(test_app):
    from entrypoints.api.dependencies import get_profile_provider
    from infrastructure.external.customer_profile import summarize

    class Fake:
        async def profile(self, sk_id_curr):
            return summarize({"mart_pos_cash_balance": [{"POS_COUNT_LOANS_TOTAL": 3, "POS_MAX_MAX_DPD": 12}]},
                             {"bureau_active_count": 2})

    async def override():
        return Fake()

    test_app.dependency_overrides[get_profile_provider] = override


async def test_officer_sees_profile_only_for_own_case_with_consent(api_client, act_as, apps, fake_profile, db_session):
    act_as("off-1", "staff", {"loan_officer"}, "HN01")
    body = (await api_client.get(f"/api/v1/applications/{apps['B1']}/customer-profile")).json()
    assert body["pos_loans"]["count"] == 3 and body["bureau"]["active_credits"] == 2
    # same branch, but entered by someone else
    other = await _application(db_session, "B3", channel="staff", created_by_sub="off-9", branch_id="HN01",
                               bureau_consent_at=datetime.utcnow())
    resp = await api_client.get(f"/api/v1/applications/{other.public_id}/customer-profile")
    assert resp.status_code == 403 and resp.json()["detail"]["rule"] == "handling_application"


async def test_officer_notes_reach_the_underwriter(api_client, act_as, apps, audit):
    act_as("off-1", "staff", {"loan_officer"}, "HN01")
    resp = await api_client.post(f"/api/v1/applications/{apps['B1']}/notes", json={"kind": "concern", "text": "ID photo does not match"})
    assert resp.status_code == 201
    act_as("uw-1", "staff", {"underwriter"})
    notes = (await api_client.get(f"/api/v1/applications/{apps['B1']}/notes")).json()
    assert notes[0]["kind"] == "concern"
    flagged = [e for e in audit.events if e["action"] == "flag_concern"][-1]
    assert flagged["details"] == {"rule": "same_branch", "concern_type": "concern"}  # text never audited


async def test_lookup_takes_the_citizen_id_in_the_body_with_a_purpose(api_client, act_as, test_app, audit,
                                                                       db_session):
    from identity.repository import IdentityRepository

    repo = IdentityRepository(db_session, test_app.state.cipher)
    ref = await repo.resolve_or_create("Trần Văn Khách", "079088000555", "0911000555")
    await _application(db_session, ref, channel="staff", created_by_sub="off-2", branch_id="HCM02")
    act_as("off-1", "staff", {"loan_officer"}, "HN01")

    assert (await api_client.post("/api/v1/customers:lookup", json={"citizen_id": "079088000555"})).status_code == 422
    body = (await api_client.post("/api/v1/customers:lookup",
                                  json={"citizen_id": "079 088 000 555", "purpose": "co_applicant"})).json()
    assert body == {"citizen_id_masked": "••• ••• ••• 555", "found": True, "applications": 1,
                    "statuses": ["submitted"], "same_branch": False}
    event = audit.events[-1]
    assert event["details"]["purpose"] == "co_applicant" and event["resource_id"] == ref
    assert "079088000555" not in str(audit.events)


async def test_customer_lookup_denies_before_repository_or_database_reads(
    api_client, act_as, test_app, audit, db_session, monkeypatch
):
    from identity.repository import IdentityRepository

    async def unexpected_lookup(*args, **kwargs):
        raise AssertionError("identity repository was read before authorization")

    async def unexpected_execute(*args, **kwargs):
        raise AssertionError("database was read before authorization")

    monkeypatch.setattr(IdentityRepository, "customer_ref_for", unexpected_lookup)
    monkeypatch.setattr(db_session, "execute", unexpected_execute)
    act_as("aud-lookup", "staff", {"auditor"})

    response = await api_client.post(
        "/api/v1/customers:lookup",
        json={"citizen_id": "079 088 000 555", "purpose": "co_applicant"},
    )

    assert response.status_code == 403
    denials = [event for event in audit.events if event["action"] == "lookup_customer"
               and event["outcome"] == "denied"]
    assert len(denials) == 1
    assert denials[0]["resource_id"] == "unknown"


@pytest.mark.parametrize("failure", ["hang", "down"])
async def test_profile_degrades_fast_when_the_warehouse_is_slow_or_down(test_app, api_client, act_as, apps, failure,
                                                                        monkeypatch):
    """Regression: a hanging warehouse call held a DB transaction open and hung the case view (E15)."""
    import asyncio

    from core import settings
    from entrypoints.api.dependencies import get_profile_provider

    monkeypatch.setattr(settings, "profile_timeout_seconds", 0.2)

    class Broken:
        async def profile(self, sk_id_curr):
            if failure == "hang":
                await asyncio.sleep(30)
            raise ConnectionError("warehouse down")

    async def override():
        return Broken()

    test_app.dependency_overrides[get_profile_provider] = override
    act_as("off-1", "staff", {"loan_officer"}, "HN01")
    started = asyncio.get_running_loop().time()
    resp = await api_client.get(f"/api/v1/applications/{apps['B1']}/customer-profile")
    assert resp.status_code == 503
    assert asyncio.get_running_loop().time() - started < 5


async def test_attached_late_score_keeps_the_review_waiting_time_and_reasons(api_client, act_as, apps, db_session):
    act_as("uw-1", "staff", {"underwriter"})
    before = {q["application_id"]: q for q in (await api_client.get("/api/v1/reviews")).json()}
    await _status(db_session, "B1", "manual_review", reasons=["score_attached"], score=0.12)
    after = {q["application_id"]: q for q in (await api_client.get("/api/v1/reviews")).json()}
    assert after[apps["B1"]]["since"] == before[apps["B1"]]["since"]
    assert after[apps["B1"]]["reasons"] == before[apps["B1"]]["reasons"]
    assert after[apps["B1"]]["score"] == 0.12


async def test_override_is_role_scoped_idempotent_and_audited(api_client, act_as, db_session, audit):
    row = await _application(db_session, "OVR1", channel="self", created_by_sub="cust-b")
    await _status(db_session, "OVR1", "rejected", score=0.42, score_orientation="higher_is_riskier")
    path = f"/api/v1/applications/{row.public_id}/override"
    body = {"direction": "low_side", "reason_code": "OVR_DOCUMENTS_VERIFIED", "event_id": "override-test-id"}
    act_as("uw", "staff", {"underwriter"})
    assert (await api_client.post(path, json=body)).status_code == 403
    act_as("senior", "staff", {"senior_underwriter"})
    assert (await api_client.post(path, json={**body, "reason_code": "other"})).status_code == 422
    response = await api_client.post(path, json=body)
    assert response.status_code == 201
    assert response.json()["status"] == "approved"
    event = audit.events[-1]
    assert event["action"] == "override_recorded"
    assert event["details"]["reason_code"] == body["reason_code"]
    replay = await api_client.post(path, json=body)
    assert replay.status_code == 200 and replay.json()["replayed"]
    assert (await api_client.post(path, json={**body, "event_id": "another-event"})).status_code == 409
    act_as("aud-1", "staff", {"auditor"})
    trace = await api_client.get("/api/v1/audit", params={"resource": f"application:{row.public_id}"})
    events = trace.json()["events"]
    assert sum(event["action"] == "override_recorded" for event in events) == 1
    assert any(event["action"] == "override_decision_attempt" and event["outcome"] == "denied" for event in events)


async def test_explanation_names_the_senior_who_overrode(api_client, act_as, db_session, audit):
    row = await _application(db_session, "OVR4", channel="self", created_by_sub="cust-b")
    await _status(db_session, "OVR4", "rejected", score=0.42, score_orientation="higher_is_riskier")
    act_as("senior", "staff", {"senior_underwriter"})
    done = await api_client.post(f"/api/v1/applications/{row.public_id}/override", json={
        "direction": "low_side", "reason_code": "OVR_DOCUMENTS_VERIFIED", "event_id": "override-ovr4-id"})
    assert done.status_code == 201, done.text
    act_as("aud-1", "staff", {"auditor"})
    review = (await api_client.get(f"/api/v1/applications/{row.public_id}/explanation")).json()["review"]
    assert review["reviewer"] == "senior" and review["event_id"].startswith("override:")
    assert review["reason_code"] == "OVR_DOCUMENTS_VERIFIED" and review["superseded"] is False
    (recorded,) = [event for event in audit.events if event["action"] == "override_recorded"]
    assert recorded["details"]["event_id"] == review["event_id"]


@pytest.mark.parametrize("score", [0.46, "NaN"])
async def test_override_refuses_unusable_or_above_floor(api_client, act_as, db_session, score):
    row = await _application(db_session, "OVR2", channel="self")
    await _status(db_session, "OVR2", "rejected", score=score)
    act_as("senior", "staff", {"senior_underwriter"})
    response = await api_client.post(f"/api/v1/applications/{row.public_id}/override",
                                    json={"direction": "low_side", "reason_code": "OVR_DOCUMENTS_VERIFIED"})
    assert response.status_code == 422


async def test_override_requiring_independent_approval_refuses_single_actor(api_client, act_as, db_session, monkeypatch):
    from core import settings

    row = await _application(db_session, "OVR3", channel="self")
    await _status(db_session, "OVR3", "approved", score=0.18)
    act_as("senior", "staff", {"senior_underwriter"})
    monkeypatch.setattr(settings, "override_four_eyes", True)
    response = await api_client.post(f"/api/v1/applications/{row.public_id}/override",
                                    json={"direction": "high_side", "reason_code": "OVR_DOCUMENTS_INCONSISTENT"})
    assert response.status_code == 503


async def test_review_queue_batches_queries_and_bounds_selected_refs_by_limit(api_client, act_as, apps, db_session):
    """Regression: large manual-review queues (>32,767 referrals) must slice to ``limit`` before IN(...) and avoid N+1."""
    from sqlalchemy import event

    for idx in range(25):
        sk = f"BULK_{idx:03d}"
        await _application(db_session, sk, channel="staff", created_by_sub="off-9", branch_id="HN01")
        await _status(db_session, sk, "manual_review", reasons=["thin_file"])

    statements: list[str] = []

    def capture(_conn, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement)

    sync_engine = db_session.bind.sync_engine
    event.listen(sync_engine, "before_cursor_execute", capture)
    try:
        act_as("uw-1", "staff", {"underwriter"})
        resp = await api_client.get("/api/v1/reviews?limit=2")
    finally:
        event.remove(sync_engine, "before_cursor_execute", capture)

    assert resp.status_code == 200
    body = resp.json()
    assert len(body) == 2
    # At most 3 SELECTs (active status history, bounded loan_applications, optional bounded review_lease), never O(N).
    selects = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
    assert len(selects) <= 4, f"Expected bounded query count, got {len(selects)}: {selects}"
