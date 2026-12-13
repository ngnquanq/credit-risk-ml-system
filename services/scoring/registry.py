"""The model versions this process can score with.

``refresh()`` is called every few seconds from a background task: it re-reads the routing file, loads
and verifies the bundles of the routed versions, and drops the others. Requests only read the result.
A version whose bundle failed verification stays out until the routing names a different manifest; a
bundle that could not be fetched (storage or Feast outage) is retried after a pause.
"""

from __future__ import annotations

from dataclasses import replace
import time
from typing import Callable, Mapping, Optional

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
        # One immutable (routing, bundles) pair. Readers take it in a single attribute read, so a request never sees a
        # routing whose champion bundle is not in the mapping it is paired with.
        self._state: tuple[Routing, Mapping[str, Bundle]] = (Routing(), {})
        # version -> (manifest sha, bundle URI, retry-not-before time or None when permanent)
        self._failed: dict[str, tuple[Optional[str], Optional[str], Optional[float]]] = {}
        self._staged: dict[str, Bundle] = {}

    @property
    def routing(self) -> Routing:
        return self._state[0]

    def snapshot(self) -> tuple[Routing, Mapping[str, Bundle]]:
        """The routing in force and the bundles that serve it, read together."""
        return self._state

    def bundle(self, version: Optional[str]) -> Optional[Bundle]:
        return self._state[1].get(version) if version else None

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
        active_routing, active_bundles = self._state
        # Bundles of the routing in force stay usable while the new routing is still loading.
        loaded = {v: b for v, b in {**active_bundles, **self._staged}.items() if v in wanted}
        for version in wanted:
            expected = routing.manifests.get(version)
            uri = routing.bundle_uri(version)
            current = loaded.get(version)
            if current is not None and (current.manifest_sha256, current.bundle_uri) == (expected, uri):
                continue
            loaded.pop(version, None)
            if not self._should_try(version, expected, uri):
                continue
            bundle = self._load(version, expected, uri)
            if bundle is not None:
                loaded[version] = bundle
        self._failed = {v: f for v, f in self._failed.items() if v in wanted}
        champion_ready = routing.champion is None or routing.champion in loaded
        serving = active_routing.champion is not None and active_routing.champion in active_bundles
        if not champion_ready and serving:
            # Cutover is atomic: keep the routing and bundles in force until the new champion can serve, and keep the
            # bundles loaded meanwhile so the next refresh does not start from nothing.
            logger.warning(
                "New champion not loaded yet, keeping the routing in force",
                event="scoring.cutover_pending",
                champion=active_routing.champion,
                wanted_champion=routing.champion,
            )
            self._staged = {v: b for v, b in loaded.items() if active_bundles.get(v) is not b}
            return
        self._staged = {}
        self._state = (routing, loaded)

    def _should_try(self, version: str, expected: Optional[str], uri: Optional[str]) -> bool:
        failure = self._failed.get(version)
        if failure is None:
            return True
        failed_sha, failed_uri, retry_at = failure
        if (failed_sha, failed_uri) != (expected, uri):
            return True
        return retry_at is not None and self._clock() >= retry_at

    def _load(self, version: str, expected: Optional[str], uri: Optional[str]) -> Optional[Bundle]:
        try:
            bundle = load_bundle(self._store, version, expected, bundle_uri=uri)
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
            self._failed[version] = (expected, uri, retry_at)
            return None
        except Exception as exc:  # storage or Feast unreachable, object missing
            logger.warning(
                "Bundle could not be loaded, will retry",
                event="scoring.bundle_load_failed",
                model_version=version,
                error=f"{type(exc).__name__}: {exc}"[:300],
            )
            self._failed[version] = (expected, uri, self._clock() + self._retry)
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
