"""Above capacity the API answers 429 with Retry-After at once; probes and scrapes are never shed."""

import asyncio

import httpx
from fastapi import FastAPI

from core.loadshed import LoadShedMiddleware


def _app(limit: int, gate: asyncio.Event):
    app = FastAPI()
    app.add_middleware(LoadShedMiddleware, max_in_flight=limit)

    @app.get("/work")
    async def work():
        await gate.wait()
        return {"ok": True}

    @app.get("/health")
    async def health():
        return {"status": "healthy"}

    @app.get("/livez")
    async def livez():
        return {"status": "alive"}

    @app.get("/readyz")
    async def readyz():
        return {"status": "ready"}

    return app


async def _run(limit, extra):
    gate = asyncio.Event()
    app = _app(limit, gate)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api") as client:
        busy = [asyncio.create_task(client.get("/work")) for _ in range(limit)]
        await asyncio.sleep(0.05)
        shed = [await client.get("/work") for _ in range(extra)]
        probes = [await client.get(p) for p in ("/health", "/livez", "/readyz")]
        gate.set()
        done = await asyncio.gather(*busy)
        after = await client.get("/work")
    return shed, probes, done, after


def test_requests_above_the_limit_get_429_with_retry_after_and_the_rest_finish():
    shed, probes, done, after = asyncio.run(_run(limit=3, extra=4))
    assert [r.status_code for r in shed] == [429] * 4
    assert all(r.headers["retry-after"] == "1" for r in shed)
    assert [r.status_code for r in probes] == [200, 200, 200]
    assert [r.status_code for r in done] == [200] * 3
    assert after.status_code == 200  # the slots are free again


def test_zero_turns_it_off():
    async def go():
        gate = asyncio.Event()
        gate.set()
        app = _app(0, gate)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api") as client:
            return (await client.get("/work")).status_code

    assert asyncio.run(go()) == 200
