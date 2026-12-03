"""Every API response carries the hardening headers ZAP checks for; a route's own header wins."""

import asyncio

import httpx
from fastapi import FastAPI, Response

from core.security_headers import SECURITY_HEADERS, SecurityHeadersMiddleware


def _app():
    app = FastAPI()
    app.add_middleware(SecurityHeadersMiddleware)

    @app.get("/ok")
    async def ok():
        return {"ok": True}

    @app.get("/custom")
    async def custom(response: Response):
        response.headers["cache-control"] = "max-age=60"
        return {"ok": True}

    return app


async def _get(path):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app()), base_url="http://api") as client:
        return await client.get(path)


def test_success_and_error_responses_carry_every_header():
    for path, status in (("/ok", 200), ("/missing", 404)):
        response = asyncio.run(_get(path))
        assert response.status_code == status
        for name, value in SECURITY_HEADERS:
            assert response.headers[name.decode()] == value.decode(), (path, name)
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["cross-origin-resource-policy"] == "same-origin"


def test_a_route_that_sets_a_header_keeps_its_value():
    response = asyncio.run(_get("/custom"))
    assert response.headers["cache-control"] == "max-age=60"
    assert response.headers["x-content-type-options"] == "nosniff"
