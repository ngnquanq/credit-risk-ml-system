"""Prometheus metrics the SLOs read (platform/foundation/observability/monitoring/rules/slo.yaml, docs/runbooks/slo.md).

``crs_api_http_requests_total{route,code}``: one count per HTTP response, labelled with a short route name
(never the raw path, so ids cannot grow the label set). ``crs_submit_to_decision_seconds``: observed by the
decision recorder when the automated decision of an application is stored (decision time minus submission time).
"""

from __future__ import annotations

import time

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

REQUESTS = Counter("crs_api_http_requests_total", "HTTP responses by route and status code", ["route", "code"])
REQUEST_SECONDS = Histogram(
    "crs_api_http_request_seconds", "HTTP request duration by route", ["route"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)
# The SLO counts a decision as good when it arrives within 15 s, so 15 must be a bucket edge.
SUBMIT_TO_DECISION = Histogram(
    "crs_submit_to_decision_seconds", "Seconds from application submission to its stored automated decision",
    buckets=(1, 2, 5, 10, 15, 30, 60, 120, 300, 900),
)
DECISIONS_TOTAL = Counter(
    "crs_decisions_total",
    "Recorded automated and fallback decisions by disposition and primary reason",
    ["status", "reason"],
)

# (method, path template) -> route name. Anything else is counted under "other".
ROUTE_NAMES = {
    ("POST", "/api/v1/applications"): "applications_submit",
    ("POST", "/api/v1/presigned-url"): "presigned_url",
    ("GET", "/api/v1/me/applications"): "applications_mine",
    ("GET", "/api/v1/applications/{application_id}"): "application_get",
    ("GET", "/api/v1/applications/{application_id}/status"): "application_status",
    ("GET", "/api/v1/applications/{application_id}/decision"): "application_decision",
    ("POST", "/api/v1/applications/{application_id}/documents"): "document_attach",
    ("POST", "/api/v1/applications/{application_id}/identity:reveal"): "identity_reveal",
    ("GET", "/health"): "health",
    ("GET", "/livez"): "livez",
    ("GET", "/readyz"): "readyz",
}


def route_name(scope: dict) -> str:
    route = scope.get("route")
    path = getattr(route, "path", None)
    if path is None:
        return "unmatched"
    return ROUTE_NAMES.get((scope.get("method", ""), path), "other")


class MetricsMiddleware:
    """Pure ASGI, so the response status is seen exactly as sent and an unhandled error is counted as 500."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path") == "/metrics":
            await self.app(scope, receive, send)
            return
        code = {"value": 500}
        started = time.perf_counter()

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                code["value"] = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            name = route_name(scope)
            REQUESTS.labels(name, str(code["value"])).inc()
            REQUEST_SECONDS.labels(name).observe(time.perf_counter() - started)


def render() -> tuple[bytes, str]:
    return generate_latest(), CONTENT_TYPE_LATEST
