"""Entry point: reconcile every few seconds, forever. ``python -m promoter.main`` (``--once`` for a single cycle)."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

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


def main(argv: list[str]) -> int:
    configure_logging(service="promoter", component="reconciler")
    settings = Settings.from_env()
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
