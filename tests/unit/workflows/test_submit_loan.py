"""Tests for SubmitLoanWorkflow orchestration."""

import pytest

from workflows.dtos import SubmitLoanInput
from workflows.submit_loan import SubmitLoanWorkflow


@pytest.fixture
def valid_input(valid_create_payload):
    return SubmitLoanInput(**valid_create_payload)


class TestSubmitLoanWorkflow:
    async def test_execute_saves_application(self, mock_loan_repo, valid_input):
        workflow = SubmitLoanWorkflow(mock_loan_repo)

        await workflow.execute(valid_input)

        mock_loan_repo.save.assert_called_once()
        saved = mock_loan_repo.save.call_args.args[0]
        assert saved.sk_id_curr == valid_input.sk_id_curr
        assert saved.details == valid_input.model_dump()

    async def test_execute_returns_submitted_status(self, mock_loan_repo, valid_input):
        output = await SubmitLoanWorkflow(mock_loan_repo).execute(valid_input)

        assert output.status == "submitted"
        assert output.application_id == valid_input.sk_id_curr
        assert output.is_approved is None

    async def test_repo_exception_propagates(self, mock_loan_repo, valid_input):
        mock_loan_repo.save.side_effect = RuntimeError("DB down")

        with pytest.raises(RuntimeError, match="DB down"):
            await SubmitLoanWorkflow(mock_loan_repo).execute(valid_input)
