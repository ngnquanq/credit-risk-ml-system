"""Refuse work above capacity with 429 and Retry-After instead of queueing until requests time out.

A replica serves a stable ~33 requests/s (100/s across the 3 floor replicas, measured); each request holds the event loop
for a few milliseconds and a database connection for about as long, so a few dozen requests in flight are normal and
hundreds mean the replica is saturated. Above ``max_in_flight`` a new request gets 429 at once: the caller backs off, the
requests already accepted still finish, and the readiness probe (not counted) keeps working.
"""

from __future__ import annotations

import json

EXEMPT_PATHS = frozenset({"/health", "/livez", "/readyz", "/metrics"})
RETRY_AFTER_SECONDS = 1


class LoadShedMiddleware:
    def __init__(self, app, max_in_flight: int):
        self.app = app
        self.max_in_flight = max_in_flight
        self.in_flight = 0

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path") in EXEMPT_PATHS or self.max_in_flight <= 0:
            await self.app(scope, receive, send)
            return
        if self.in_flight >= self.max_in_flight:
            body = json.dumps({"detail": "Too many requests in progress, retry shortly"}).encode()
            await send({"type": "http.response.start", "status": 429, "headers": [
                (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                (b"retry-after", str(RETRY_AFTER_SECONDS).encode())]})
            await send({"type": "http.response.body", "body": body})
            return
        self.in_flight += 1
        try:
            await self.app(scope, receive, send)
        finally:
            self.in_flight -= 1
