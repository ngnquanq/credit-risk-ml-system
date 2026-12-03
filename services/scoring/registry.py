"""The model versions this process can score with.

``refresh()`` is called every few seconds from a background task: it re-reads the routing file, loads
and verifies the bundles of the routed versions, and drops the others. Requests only read the result.
A version whose bundle failed verification stays out until the routing names a different manifest; a
bundle that could not be fetched (storage or Feast outage) is retried after a pause.
"""

from __future__ import annotations

from dataclasses import replace
import time
from typing import Callable, Optional

from loguru import logger

from scoring import metrics
from scoring.bundles import Bundle, BundleRejected, BundleStore, load_bundle
from scoring.features import FeatureSource
from scoring.routing import Routing, RoutingWatcher


class ModelRegistry:
    def __init__(
        self,
        watcher: RoutingWatcher,
        store: BundleStore,
        features: FeatureSource,
        retry_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._watcher = watcher
        self._store = store
        self._features = features
        self._retry = retry_seconds
        self._clock = clock
        self._bundles: dict[str, Bundle] = {}
        # version -> (manifest sha it failed with, retry-not-before time or None when permanent)
        self._failed: dict[str, tuple[Optional[str], Optional[float]]] = {}

    @property
    def routing(self) -> Routing:
        return self._watcher.current

    def bundle(self, version: Optional[str]) -> Optional[Bundle]:
        return self._bundles.get(version) if version else None

    def refresh(self) -> None:
        previous = self._watcher.current
        routing, changed, error = self._watcher.poll()
        if error:
            logger.warning("Routing file not used, keeping the previous routing", event="scoring.routing_invalid", error=error)
        if changed:
            logger.info(
                "Routing changed",
                event="scoring.routing_changed",
                model_version=routing.champion,
                champion=routing.champion,
                challenger=routing.challenger,
                previous=routing.previous,
                updated_at=routing.updated_at,
                previous_champion=previous.champion,
                previous_challenger=previous.challenger,
            )
        wanted = routing.versions
        loaded = {v: b for v, b in self._bundles.items() if v in wanted}
        for version in wanted:
            expected = routing.manifests.get(version)
            current = loaded.get(version)
            if current is not None and current.manifest_sha256 == expected:
                continue
            loaded.pop(version, None)
            if not self._should_try(version, expected):
                continue
            bundle = self._load(version, expected)
            if bundle is not None:
                loaded[version] = bundle
        self._bundles = loaded
        self._failed = {v: f for v, f in self._failed.items() if v in wanted}

    def _should_try(self, version: str, expected: Optional[str]) -> bool:
        failure = self._failed.get(version)
        if failure is None:
            return True
        failed_sha, retry_at = failure
        if failed_sha != expected:
            return True
        return retry_at is not None and self._clock() >= retry_at

    def _load(self, version: str, expected: Optional[str]) -> Optional[Bundle]:
        try:
            bundle = load_bundle(self._store, version, expected)
            bundle = replace(bundle, feast_columns=self._features.resolve(bundle))
        except BundleRejected as exc:
            metrics.BUNDLE_REJECTED.labels(reason=exc.reason).inc()
            logger.error(
                "Bundle rejected, it will not be used",
                event="scoring.bundle_rejected",
                model_version=version,
                reason=exc.reason,
                detail=exc.detail,
            )
            # A tampered or inconsistent bundle stays out. A bundle whose features the registry does not list yet is
            # retried: the registry can lag behind the bundle (feast apply after the promoter, or a cold registry read
            # at pod start), and a permanent rejection would leave this pod without that version until a restart.
            retry_at = self._clock() + self._retry if exc.reason == "features_not_in_registry" else None
            self._failed[version] = (expected, retry_at)
            return None
        except Exception as exc:  # storage or Feast unreachable, object missing
            logger.warning(
                "Bundle could not be loaded, will retry",
                event="scoring.bundle_load_failed",
                model_version=version,
                error=f"{type(exc).__name__}: {exc}"[:300],
            )
            self._failed[version] = (expected, self._clock() + self._retry)
            return None
        self._failed.pop(version, None)
        logger.info(
            "Bundle loaded",
            event="scoring.bundle_loaded",
            model_version=version,
            manifest_sha256=bundle.manifest_sha256,
            n_features=len(bundle.feature_order),
        )
        return bundle
