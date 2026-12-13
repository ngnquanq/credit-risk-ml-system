"""Integration tests for POST /api/v1/applications validation and failures."""


import pytest


@pytest.fixture
def real_submission_repository(test_app, db_session, monkeypatch):
    from entrypoints.api.dependencies import get_submit_loan_workflow
    from infrastructure.persistence.postgres_loan_repo import PostgresLoanRepository
    from workflows.submit_loan import SubmitLoanWorkflow

    async def real_workflow():
        return SubmitLoanWorkflow(PostgresLoanRepository(db_session, insert_only=True))

    monkeypatch.setitem(test_app.dependency_overrides, get_submit_loan_workflow, real_workflow)


class TestCreateApplication:
    async def test_post_valid_payload_returns_the_opaque_id(self, api_client, valid_payload):
        resp = await api_client.post("/api/v1/applications", json=valid_payload)
        assert resp.status_code == 201
        body = resp.json()
        assert set(body) == {"id", "status"} and body["status"] == "submitted"
        assert len(body["id"]) == 36

    async def test_post_missing_required_fields_returns_422(self, api_client):
        resp = await api_client.post("/api/v1/applications", json={"amt_credit": 1})
        assert resp.status_code == 422

    async def test_post_without_identity_returns_422(self, api_client, valid_payload):
        valid_payload.pop("applicant")
        assert (await api_client.post("/api/v1/applications", json=valid_payload)).status_code == 422

    async def test_post_invalid_enum_returns_422(self, api_client, valid_payload):
        valid_payload["code_gender"] = "X"
        resp = await api_client.post("/api/v1/applications", json=valid_payload)
        assert resp.status_code == 422

    async def test_post_invalid_amounts_returns_422(self, api_client, valid_payload):
        valid_payload["amt_income_total"] = 0  # gt=0 violation
        resp = await api_client.post("/api/v1/applications", json=valid_payload)
        assert resp.status_code == 422

    async def test_workflow_exception_returns_500(self, api_client, mock_workflow, valid_payload):
        mock_workflow.execute.side_effect = RuntimeError("boom")
        resp = await api_client.post("/api/v1/applications", json=valid_payload)
        assert resp.status_code == 500

    async def test_idempotency_key_replays_original_response_without_reexecuting(
        self, api_client, mock_workflow, valid_payload
    ):
        headers = {"Idempotency-Key": "req-retry-001"}
        first = await api_client.post("/api/v1/applications", json=valid_payload, headers=headers)
        second = await api_client.post("/api/v1/applications", json=valid_payload, headers=headers)
        assert first.status_code == 201
        assert second.status_code == 200
        assert second.headers.get("Idempotency-Replayed") == "true"
        assert second.json() == first.json()
        assert mock_workflow.execute.await_count == 1

    async def test_idempotency_key_with_different_payload_returns_409(
        self, api_client, valid_payload
    ):
        headers = {"Idempotency-Key": "req-conflict-001"}
        first = await api_client.post("/api/v1/applications", json=valid_payload, headers=headers)
        assert first.status_code == 201
        changed = dict(valid_payload, amt_credit=valid_payload["amt_credit"] + 1000.0)
        second = await api_client.post("/api/v1/applications", json=changed, headers=headers)
        assert second.status_code == 409

    async def test_idempotency_key_ignores_the_random_upload_ids_of_a_retry(
        self, api_client, valid_payload, mock_workflow, upload
    ):
        headers = {"Idempotency-Key": "req-reupload-001"}
        with_documents = dict(valid_payload, document_ids={"document_id_2": upload("off-1")})
        first = await api_client.post("/api/v1/applications", json=with_documents, headers=headers)
        assert first.status_code == 201
        reuploaded = dict(valid_payload, document_ids={"document_id_2": upload("off-1")})
        second = await api_client.post("/api/v1/applications", json=reuploaded, headers=headers)
        assert second.status_code == 200
        assert second.headers.get("Idempotency-Replayed") == "true"
        assert second.json()["id"] == first.json()["id"]
        assert mock_workflow.execute.await_count == 1

    async def test_idempotency_key_with_a_dropped_document_returns_409(
        self, api_client, valid_payload, upload
    ):
        headers = {"Idempotency-Key": "req-dropped-doc-001"}
        with_documents = dict(valid_payload, document_ids={"document_id_2": upload("off-1")})
        assert (await api_client.post("/api/v1/applications", json=with_documents, headers=headers)).status_code == 201
        without = dict(valid_payload, document_ids={})
        assert (await api_client.post("/api/v1/applications", json=without, headers=headers)).status_code == 409

    async def test_idempotency_key_is_scoped_per_caller(
        self, api_client, act_as, mock_workflow, valid_payload
    ):
        headers = {"Idempotency-Key": "shared-key-001"}
        first = await api_client.post("/api/v1/applications", json=valid_payload, headers=headers)
        assert first.status_code == 201
        act_as("off-2", "staff", {"loan_officer"}, branch_id="HN02")
        second = await api_client.post("/api/v1/applications", json=valid_payload, headers=headers)
        assert second.status_code == 201
        assert second.json()["id"] != first.json()["id"]
        assert mock_workflow.execute.await_count == 2

    async def test_expired_idempotency_key_allows_fresh_submission(
        self, api_client, db_session, real_submission_repository, valid_payload
    ):
        from datetime import datetime, timedelta, timezone
        from sqlalchemy import update
        from infrastructure.persistence.models.sqlalchemy_models import ApplicationIdempotency

        headers = {"Idempotency-Key": "req-expire-001"}
        first = await api_client.post("/api/v1/applications", json=valid_payload, headers=headers)
        assert first.status_code == 201
        await db_session.execute(
            update(ApplicationIdempotency)
            .where(ApplicationIdempotency.idempotency_key == "req-expire-001")
            .values(expires_at=datetime.now(timezone.utc) - timedelta(minutes=1))
        )
        await db_session.commit()
        duplicate = await api_client.post("/api/v1/applications", json=valid_payload, headers=headers)
        assert duplicate.status_code == 409
        new_applicant = dict(valid_payload["applicant"], citizen_id="001099000124")
        second = await api_client.post(
            "/api/v1/applications", json=dict(valid_payload, applicant=new_applicant), headers=headers
        )
        assert second.status_code == 201
        assert second.json()["id"] != first.json()["id"]

    async def test_idempotency_commit_failure_rolls_back_the_application(
        self, api_client, db_session, real_submission_repository, valid_payload, monkeypatch
    ):
        from sqlalchemy import select

        from infrastructure.persistence.models.sqlalchemy_models import ApplicationIdempotency, LoanApplication

        async def fail_commit():
            raise RuntimeError("commit interrupted")

        headers = {"Idempotency-Key": "commit-interrupted"}
        with monkeypatch.context() as patch:
            patch.setattr(db_session, "commit", fail_commit)
            failed = await api_client.post("/api/v1/applications", json=valid_payload, headers=headers)

        assert failed.status_code == 500
        assert await db_session.scalar(select(LoanApplication)) is None
        assert await db_session.scalar(select(ApplicationIdempotency)) is None

        created = await api_client.post("/api/v1/applications", json=valid_payload, headers=headers)
        assert created.status_code == 201
        replayed = await api_client.post("/api/v1/applications", json=valid_payload, headers=headers)
        assert replayed.status_code == 200
        assert replayed.json() == created.json()
        assert str((await db_session.scalar(select(LoanApplication))).public_id) == created.json()["id"]

    async def test_blank_idempotency_key_returns_422(self, api_client, valid_payload):
        resp = await api_client.post(
            "/api/v1/applications", json=valid_payload, headers={"Idempotency-Key": "   "}
        )
        assert resp.status_code == 422


class TestGetApplication:
    async def test_get_nonexistent_returns_404(self, api_client):
        resp = await api_client.get("/api/v1/applications/NONEXISTENT")
        assert resp.status_code == 404

    async def test_get_status_nonexistent_returns_404(self, api_client):
        resp = await api_client.get("/api/v1/applications/NONEXISTENT/status")
        assert resp.status_code == 404
