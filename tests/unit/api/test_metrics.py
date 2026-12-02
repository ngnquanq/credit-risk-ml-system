"""Prometheus metrics of the API (crs_api_http_requests_total) and the SLO's submit-to-decision histogram."""

import pytest
from fastapi import FastAPI, HTTPException
import asyncio

import httpx
from prometheus_client import generate_latest

from core import metrics


def _count(route: str, code: str) -> float:
    return metrics.REQUESTS.labels(route, code)._value.get()


class _Client:
    """One request per call through the ASGI app; unhandled errors become a 500 like the server's own middleware."""

    def __init__(self, app):
        self._app = app

    def _call(self, method, path):
        async def go():
            transport = httpx.ASGITransport(app=self._app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:
                return await client.request(method, path)

        return asyncio.run(go())

    def get(self, path):
        return self._call("GET", path)

    def post(self, path):
        return self._call("POST", path)


@pytest.fixture
def client():
    app = FastAPI()
    app.add_middleware(metrics.MetricsMiddleware)

    @app.post("/api/v1/applications")
    async def submit(ok: bool = True):
        if not ok:
            raise HTTPException(status_code=503, detail="down")
        return {"id": "x"}

    @app.get("/api/v1/applications/{application_id}/status")
    async def status(application_id: str):
        return {"status": "submitted"}

    @app.get("/api/v1/other/{thing}")
    async def other(thing: str):
        return {}

    @app.get("/boom")
    async def boom():
        raise RuntimeError("bug")

    @app.get("/metrics")
    async def scrape():
        return {}

    return _Client(app)


def test_submit_is_counted_by_route_name_and_code(client):
    before_ok, before_503 = _count("applications_submit", "200"), _count("applications_submit", "503")
    client.post("/api/v1/applications")
    client.post("/api/v1/applications?ok=false")
    assert _count("applications_submit", "200") == before_ok + 1
    assert _count("applications_submit", "503") == before_503 + 1


def test_ids_never_become_label_values(client):
    before = _count("application_status", "200")
    client.get("/api/v1/applications/6f1c0d5e-0000-0000-0000-000000000001/status")
    client.get("/api/v1/applications/6f1c0d5e-0000-0000-0000-000000000002/status")
    assert _count("application_status", "200") == before + 2
    assert "6f1c0d5e" not in generate_latest().decode()


def test_unknown_route_template_is_other_and_unmatched_is_404(client):
    other, unmatched = _count("other", "200"), _count("unmatched", "404")
    client.get("/api/v1/other/1")
    client.get("/nowhere")
    assert _count("other", "200") == other + 1
    assert _count("unmatched", "404") == unmatched + 1


def test_unhandled_error_counts_as_500(client):
    before = _count("other", "500")
    assert client.get("/boom").status_code == 500
    assert _count("other", "500") == before + 1


def test_scraping_does_not_count_itself(client):
    before = generate_latest().decode().count('route="metrics"')
    client.get("/metrics")
    assert generate_latest().decode().count('route="metrics"') == before == 0


def test_the_slo_names_exist():
    text = generate_latest().decode()
    assert "crs_api_http_requests_total" in text
    assert "crs_submit_to_decision_seconds" in text


def test_decision_latency_has_the_15_second_bucket_the_slo_reads():
    assert 15.0 in metrics.SUBMIT_TO_DECISION._upper_bounds
