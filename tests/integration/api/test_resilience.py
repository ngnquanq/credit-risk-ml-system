"""Failure mapping and metrics of the real app: a failing dependency is a 503 with Retry-After, never a bare 500."""

import pytest
from sqlalchemy import exc as sa_exc


class _Orig(Exception):
    def __init__(self, sqlstate):
        super().__init__("db")
        self.sqlstate = sqlstate


def _db_error(cls, sqlstate):
    return cls("INSERT", {}, _Orig(sqlstate))


@pytest.mark.parametrize("error", [
    _db_error(sa_exc.OperationalError, "53300"),  # too many clients
    sa_exc.TimeoutError("QueuePool limit reached"),
    ConnectionRefusedError(),
])
async def test_dependency_failure_on_submit_is_503_with_retry_after(api_client, mock_workflow, valid_payload, error):
    mock_workflow.execute.side_effect = error
    resp = await api_client.post("/api/v1/applications", json=valid_payload)
    assert resp.status_code == 503
    assert resp.headers["retry-after"] == "5"


async def test_database_check_violation_is_a_client_error(api_client, mock_workflow, valid_payload):
    mock_workflow.execute.side_effect = _db_error(sa_exc.IntegrityError, "23514")
    assert (await api_client.post("/api/v1/applications", json=valid_payload)).status_code == 422


async def test_duplicate_customer_race_is_409(api_client, mock_workflow, valid_payload):
    mock_workflow.execute.side_effect = _db_error(sa_exc.IntegrityError, "23505")
    assert (await api_client.post("/api/v1/applications", json=valid_payload)).status_code == 409


async def test_unknown_field_is_422_and_not_stored(api_client, mock_workflow, valid_payload):
    resp = await api_client.post("/api/v1/applications", json={**valid_payload, "surprise": 1})
    assert resp.status_code == 422
    mock_workflow.execute.assert_not_called()


async def test_renting_is_rejected_and_the_database_value_is_accepted(api_client, valid_payload):
    assert (await api_client.post("/api/v1/applications", json={**valid_payload, "name_housing_type": "Renting"})).status_code == 422
    resp = await api_client.post("/api/v1/applications", json={**valid_payload, "name_housing_type": "Rented apartment"})
    assert resp.status_code == 201


async def test_metrics_endpoint_counts_submissions_by_route_and_code(api_client, mock_workflow, valid_payload):
    await api_client.post("/api/v1/applications", json=valid_payload)
    mock_workflow.execute.side_effect = _db_error(sa_exc.OperationalError, "53300")
    await api_client.post("/api/v1/applications", json=valid_payload)
    body = (await api_client.get("/metrics")).text
    assert 'crs_api_http_requests_total{code="201",route="applications_submit"}' in body
    assert 'crs_api_http_requests_total{code="503",route="applications_submit"}' in body
    assert "crs_submit_to_decision_seconds" in body

