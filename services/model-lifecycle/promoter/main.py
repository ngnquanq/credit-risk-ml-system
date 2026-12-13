"""Entry point: reconcile every few seconds, forever. ``python -m promoter.main`` (``--once`` for a single cycle).

``--once --publish-only`` is the Triton init container: store the champion and challenger in the buckets (with retries),
or restore the verified routed repository. It writes neither routing nor Triton runtime state.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Callable

from loguru import logger

from observability import configure_logging
from promoter.config import Settings
from promoter.mlflow_source import MlflowSource
from promoter.reconcile import Reconciler
from promoter.routing import ConfigMapRoutingStore
from promoter.storage import S3Storage
from promoter.triton import HttpTriton


def build(settings: Settings) -> Reconciler:
    return Reconciler(
        settings,
        MlflowSource(settings.mlflow_model_name, os.environ.get("MLFLOW_TRACKING_URI")),
        S3Storage(settings.triton_model, settings.models_bucket, settings.bundles_bucket, settings.s3_endpoint_url),
        HttpTriton(
            settings.triton_url,
            settings.triton_model,
            timeout=settings.request_timeout_seconds,
            load_timeout=settings.load_timeout_seconds,
        ),
        ConfigMapRoutingStore(settings.routing_namespace, settings.routing_configmap),
    )


def build_publisher(settings: Settings) -> Reconciler:
    """A reconciler with read access to routing and no Triton client."""
    return Reconciler(
        settings,
        MlflowSource(settings.mlflow_model_name, os.environ.get("MLFLOW_TRACKING_URI")),
        S3Storage(settings.triton_model, settings.models_bucket, settings.bundles_bucket, settings.s3_endpoint_url),
        None,  # type: ignore[arg-type]  # never used by publish_only
        ConfigMapRoutingStore(settings.routing_namespace, settings.routing_configmap, in_cluster_only=True),
    )


def publish_only(settings: Settings, argv: list[str], sleep: Callable[[float], None] = time.sleep) -> int:
    attempts = int(_option(argv, "--attempts", os.environ.get("PUBLISH_ATTEMPTS", "8")))
    backoff = float(_option(argv, "--backoff", os.environ.get("PUBLISH_BACKOFF_SECONDS", "5")))
    publisher = build_publisher(settings)
    for attempt in range(1, attempts + 1):
        try:
            outcome = publisher.publish_only()
            logger.info("publish-only: {} (attempt {}/{})", outcome, attempt, attempts)
            return 0
        except Exception as exc:  # MLflow or the bucket not ready yet, a bundle that does not verify, a manifest conflict
            logger.error("publish-only: attempt {}/{} failed: {}: {}", attempt, attempts, type(exc).__name__, exc)
            if attempt < attempts:
                sleep(min(backoff * 2 ** (attempt - 1), 60.0))
    logger.error("publish-only: giving up after {} attempts; the pod restarts this container", attempts)
    return 1


def _option(argv: list[str], name: str, default: str) -> str:
    return argv[argv.index(name) + 1] if name in argv else default


def main(argv: list[str]) -> int:
    configure_logging(service="promoter", component="reconciler")
    settings = Settings.from_env()
    if "--publish-only" in argv:
        return publish_only(settings, argv)
    reconciler = build(settings)
    reconciler = build(settings)
    heartbeat = Path(settings.heartbeat_path)
    once = "--once" in argv
    while True:
        try:
            outcome = reconciler.run_once()
            logger.debug("Cycle finished: {}", outcome)
        except Exception:  # MLflow, S3 or the API server being down is routine: log it and try again
            logger.exception("Reconcile cycle failed")
            if once:
                return 1
        heartbeat.write_text(str(time.time()))
        if once:
            return 0
        time.sleep(settings.interval_seconds)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
