"""Credit risk scoring service (FastAPI).

- POST /v1/score-by-id  score an application from the online feature store. Called by the Knative
                        Sequence fed from hc.feature_ready; the reply goes to hc.scoring. Accepts plain JSON
                        or a CloudEvent and answers with ``ce-*`` headers.
- POST /v1/score        score raw model inputs sent in the request
- GET  /healthz         reports the routed versions
- GET  /livez           process liveness
- GET  /readyz          champion bundle readiness
- GET  /metrics         Prometheus metrics

Run: ``uvicorn --factory scoring.app:build_app --host 0.0.0.0 --port 8080``.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
import json
import os
import time
import uuid
from typing import Any, Optional

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from loguru import logger
from opentelemetry import trace
from opentelemetry.propagate import extract
from observability.tracing import join_application_trace
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from scoring import metrics
from scoring.bundles import S3BundleStore
from scoring.config import ScoringSettings
from scoring.engine import ScoringEngine
from scoring.features import FeastFeatureSource
from scoring.policy import build_policy
from scoring.registry import ModelRegistry
from scoring.routing import RoutingWatcher
from scoring.schemas import ScoreByIdRequest, ScoreRequest, ScoreResponse
from scoring.triton import TritonScorer

tracer = trace.get_tracer("scoring")


def _cloudevent_response(data: dict, sk_id_curr: str) -> JSONResponse:
    """Wrap the decision in CloudEvent headers so the Knative Sequence forwards the reply."""
    return JSONResponse(
        content=data,
        headers={
            "ce-specversion": "1.0",
            "ce-type": "dev.knative.scoring.response",
            "ce-source": f"/scoring/{os.environ.get('HOSTNAME', 'credit-risk').split('-predictor')[0]}",
            "ce-id": str(uuid.uuid4()),
            "ce-subject": sk_id_curr,
        },
    )


def _trace_headers(request: Request) -> dict:
    """Only W3C trace identifiers; baggage can carry user supplied data."""
    return {key: request.headers[key] for key in ("traceparent", "tracestate") if key in request.headers}


def _trace_context(request: Request):
    return extract(_trace_headers(request))


def create_app(
    settings: Optional[ScoringSettings] = None,
    *,
    registry: Optional[ModelRegistry] = None,
    engine: Optional[ScoringEngine] = None,
    features: Any = None,
    triton: Any = None,
) -> FastAPI:
    """Build the app. With no arguments it wires the real Feast, S3 and Triton clients (all created lazily)."""
    settings = settings or ScoringSettings()
    policy = build_policy(settings)
    owned_triton = None
    if engine is None:
        features = features or FeastFeatureSource(settings)
        if registry is None:
            store = S3BundleStore(
                endpoint_url=settings.bundle_endpoint_url,
                bucket=settings.bundle_bucket,
                prefix=settings.bundle_prefix,
                access_key_id=settings.bundle_access_key_id,
                secret_access_key=settings.bundle_secret_access_key,
                region=settings.bundle_region,
            )
            registry = ModelRegistry(
                RoutingWatcher(settings.routing_path), store, features, retry_seconds=settings.bundle_retry_seconds
            )
        if triton is None:
            owned_triton = triton = TritonScorer(settings.triton_url, settings.triton_model)
        engine = ScoringEngine(settings=settings, policy=policy, registry=registry, triton=triton, features=features)
    if registry is None:
        raise ValueError("A model registry is required with an injected scoring engine")

    async def _watch() -> None:
        while True:
            try:
                await asyncio.to_thread(registry.refresh)
            except Exception as exc:  # a bad refresh must not stop the loop
                logger.error("Routing refresh failed", event="scoring.refresh_failed", error=repr(exc)[:300])
            await asyncio.sleep(settings.routing_poll_seconds)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if hasattr(features, "start"):
            try:
                await asyncio.to_thread(features.start)
            except Exception as exc:  # retried on first use; scoring is unavailable until it works
                logger.error("Feast not ready at start", event="scoring.feast_not_ready", error=repr(exc)[:300])
        try:
            await asyncio.to_thread(registry.refresh)
        except Exception as exc:
            logger.error("Initial routing refresh failed", event="scoring.refresh_failed", error=repr(exc)[:300])
        task = asyncio.create_task(_watch())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            if owned_triton is not None:
                await asyncio.to_thread(owned_triton.close)

    app = FastAPI(title="Credit Risk Scoring", lifespan=lifespan)

    @app.get("/livez")
    def liveness() -> dict[str, str]:
        return {"status": "alive"}

    @app.get("/readyz")
    def readiness(response: Response) -> dict[str, str]:
        if registry.bundle(registry.routing.champion) is None:
            response.status_code = 503
            return {"status": "unavailable"}
        return {"status": "ready"}

    @app.get("/healthz")
    def health() -> dict:
        routing = registry.routing
        return {
            "status": "healthy",
            "timestamp": datetime.now(timezone.utc).replace(tzinfo=None).isoformat(),
            "model": settings.model_name,
            "version": routing.champion,
            "challenger": routing.challenger,
            "champion_loaded": registry.bundle(routing.champion) is not None,
        }

    @app.get("/metrics")
    def prometheus() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.post("/v1/score")
    async def score(req: ScoreRequest, request: Request) -> dict:
        with tracer.start_as_current_span(
            "scoring.inference", context=_trace_context(request), record_exception=False, set_status_on_exception=False
        ) as span:
            span.set_attribute("scoring.operation", "direct")
            try:
                event = await engine.decide(req.features, "direct")
            except Exception:
                span.set_status(trace.Status(trace.StatusCode.ERROR))
                raise
            resp = ScoreResponse(
                probability=event.get("probability"),
                band=event["band"],
                status=event["status"],
                reasons=event["reasons"],
                reason_codes=event["reason_codes"],
                bands=event["bands"],
                model_name=event["model"],
                model_version=event["model_version"],
            )
            logger.info("Direct score", event="scoring.direct", user_id=req.user_id, band=event["band"])
            return resp.model_dump()

    @app.post("/v1/score-by-id")
    async def score_by_id(request: Request):
        """Knative Eventing entry point. Parses the raw body: KafkaSource may send no Content-Type."""
        started = time.perf_counter()
        raw_body = await request.body()
        try:
            body = json.loads(raw_body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            metrics.REQUESTS.labels(outcome="invalid").inc()
            return JSONResponse(status_code=422, content={"detail": f"Invalid JSON: {exc}"})
        if isinstance(body, dict) and "specversion" in body and "data" in body:
            body = body["data"]  # CloudEvents envelope
        try:
            req = ScoreByIdRequest(**body)
        except Exception as exc:
            metrics.REQUESTS.labels(outcome="invalid").inc()
            return JSONResponse(status_code=422, content={"detail": f"Validation error: {exc}"})
        sk_id_curr = str(req.sk_id_curr)
        # The Knative path keeps no trace of the feature consumers: join the application's trace by its key.
        context, links = join_application_trace(sk_id_curr, _trace_headers(request))
        with tracer.start_as_current_span(
            "scoring.inference", context=context, links=links, record_exception=False, set_status_on_exception=False
        ) as span:
            span.set_attribute("scoring.operation", "by_id")
            try:
                event, timings = await engine.decide_by_id(sk_id_curr, request.headers.get("ce-id"), req.returning_customer)
            except Exception:
                span.set_status(trace.Status(trace.StatusCode.ERROR))
                raise
            response = _cloudevent_response(event, sk_id_curr)
            logger.info(
                "score-by-id timing",
                event="scoring.timing",
                sk_id_curr=sk_id_curr,
                body_bytes=len(raw_body),
                total_ms=round((time.perf_counter() - started) * 1000, 3),
                **timings,
            )
            return response

    return app


def build_app() -> FastAPI:
    """Factory for uvicorn (``--factory``): configures logging, then wires the real clients."""
    from observability import configure_logging
    from scoring.tracing import configure_tracing

    settings = ScoringSettings()
    configure_logging(service="scoring", component="inference", level=settings.log_level, fmt=settings.log_format)
    configure_tracing("scoring")
    return create_app(settings)
