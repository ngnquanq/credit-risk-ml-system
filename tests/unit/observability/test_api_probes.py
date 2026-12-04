"""Health diagnostics and Kubernetes probe status during a database failure."""

from unittest.mock import AsyncMock

import httpx
import pytest

from entrypoints.api.main import app, get_db


@pytest.mark.parametrize("database_available", [True, False])
async def test_readiness_checks_database_without_affecting_liveness(monkeypatch, database_available):
    db = AsyncMock()
    if not database_available:
        db.execute.side_effect = ConnectionError("database unavailable")

    async def database_session():
        yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, database_session)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/livez")).status_code == 200
        db.execute.assert_not_called()
        assert (await client.get("/readyz")).status_code == (200 if database_available else 503)
        diagnostic = await client.get("/health")
    assert diagnostic.status_code == 200
    assert diagnostic.json()["status"] == ("healthy" if database_available else "unhealthy")
