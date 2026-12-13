"""One reconcile cycle: make Triton and the routing ConfigMap match the MLflow aliases, or change nothing.

Stateless: everything it needs is in MLflow (desired), the buckets and the routing ConfigMap (actual). A crash at any
point is repaired by the next cycle, because each step checks what already exists before it acts and never overwrites a
version folder. The routing ConfigMap is written last, only after every version it names is loaded and has passed parity.
"""

from __future__ import annotations

import shutil
import time
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from loguru import logger

from promoter.bundle import BundleError, manifest_sha, read_manifest, sha256_bytes, verify_bundle
from promoter.config import Settings
from promoter.mlflow_source import Desired, ModelVersion, Source
from promoter.parity import ParityError, ParityResult, check_parity
from promoter.routing import ROLES, Routing, RoutingStore, ServingRoute, plan
from promoter.storage import ConflictError, Storage
from promoter.triton import Triton, TritonError, render_config
from serving_bundle import parse_manifest

Emit = Callable[..., None]
Gate = Callable[[dict, dict, dict], "tuple[bool, list[str]]"]  # (version tags, run metrics, thresholds) -> (ok, reasons)


def missing_gate(tags: dict, metrics: dict, thresholds: dict) -> tuple[bool, list[str]]:
    return False, ["validation gate not installed"]


def default_gate() -> Gate:
    """The credit-risk validation gate (services/model-lifecycle/validation/gate.py), or a gate that refuses every champion."""
    try:
        from validation.gate import Thresholds, champion_ready
    except ImportError:
        return missing_gate

    def gate(tags: dict, metrics: dict, thresholds: dict) -> tuple[bool, list[str]]:
        # VALIDATION_THRESHOLDS arrives as a plain mapping; unknown keys raise instead of being ignored.
        return champion_ready(tags, metrics, Thresholds.from_mapping(thresholds or {}))

    return gate


def log_event(event: str, **fields) -> None:
    """Audit and diagnostic events go through the repo logging contract (libs/observability)."""
    level = "WARNING" if event.endswith("_rejected") else "INFO"
    bound = logger.bind(event=event, **fields)
    bound.log(level, event.replace(".", " ").replace("_", " "))


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _triplet(r: Routing) -> tuple[str, str | None, str | None]:
    return r.champion, r.challenger, r.previous


class Reconciler:
    def __init__(
        self,
        settings: Settings,
        source: Source,
        storage: Storage,
        triton: Triton,
        routing: RoutingStore,
        *,
        emit: Emit = log_event,
        gate: Gate | None = None,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], str] = _utc_now,
    ):
        self.s = settings
        self.source = source
        self.storage = storage
        self.triton = triton
        self.routing = routing
        self.emit = emit
        self.gate = gate or default_gate()
        self.clock = clock
        self.now = now
        self._dirs: dict[str, Path] = {}
        self._cooldown: dict[tuple[str, str | None], float] = {}

    # --- one cycle -------------------------------------------------------------------------------------------
    def run_once(self) -> str:
        desired = self.source.desired()
        if desired.champion is None:
            logger.warning("No champion alias on {}; routing left as it is", self.s.mlflow_model_name)
            return "no_champion"
        key = (desired.champion.version, desired.challenger.version if desired.challenger else None)
        until = self._cooldown.get(key)
        if until is not None and self.clock() < until:
            return "cooldown"
        outcome = self._reconcile(desired, key)
        self._prune()
        return outcome

    def _reconcile(self, desired: Desired, key) -> str:
        current = self.routing.read()
        champion, challenger = desired.champion, desired.challenger

        # 0. A new champion decides credit for people, so it must be validated and approved first. Nothing is stored
        #    or loaded for a version that fails. (A challenger is shadow-scored only and is not held to this.)
        if current is None or current.champion != champion.version:
            metrics = dict(champion.metrics)
            if current is not None and self.s.validation_thresholds.get("max_auc_regression") is not None:
                try:
                    metrics["reference_val_auc"] = self.source.by_version(current.champion).metrics.get("val_auc")
                except Exception as exc:  # a missing reference refuses inside the gate
                    logger.warning("Cannot read val_auc of serving champion {}: {}", current.champion, exc)
            ok, reasons = self.gate({**champion.tags, "registry.version": champion.version}, metrics, dict(self.s.validation_thresholds))
            if not ok:
                return self._reject(
                key, current, [champion.version], "validation_failed", "; ".join(reasons) or "refused", desired, reasons=reasons
            )

        # New training runs carry a digest tag and staged Parquet artifact. Keep a
        # currently routed legacy champion usable; legacy versions without lineage
        # are also accepted through the historical path for compatibility.
        expected_data_digest = champion.tags.get("dataset_digest")
        new_champion = current is None or current.champion != champion.version
        if self.s.strict_lineage and new_champion and not expected_data_digest:
            return self._reject(
                key, current, [champion.version], "lineage_missing",
                "strict lineage enforcement requires dataset_digest on a new champion", desired,
            )
        if expected_data_digest and new_champion:
            try:
                fetch_frame = getattr(self.source, "fetch_training_frame")
                freeze_frame = getattr(self.storage, "freeze_training_data")
                local_frame = fetch_frame(champion, Path(self.s.workdir) / "lineage" / champion.version)
                frozen_uri = freeze_frame(champion.version, local_frame, expected_data_digest)
                self.source.mark_frozen_extract(champion, frozen_uri)
                self.emit("model.lineage_frozen", model=self.s.mlflow_model_name, version=champion.version,
                          dataset_digest=expected_data_digest, frozen_extract_uri=frozen_uri)
            except Exception as exc:
                return self._reject(key, current, [champion.version], "lineage_failed", str(exc), desired)

        # 1. Stored, verified and write-once. A champion that fails here stops everything; a challenger that fails
        #    is skipped so that it can never block a champion switch or an emergency rollback.
        shas: dict[str, str] = {}
        routed = self._locations(current)
        locations = dict(routed)
        try:
            shas[champion.version], locations[champion.version] = self._ensure_stored(champion, current, locations)
        except (ConflictError, BundleError) as exc:
            return self._reject(key, current, [champion.version], _reason(exc), str(exc), desired)
        keep_challenger = False
        if challenger is not None:
            try:
                shas[challenger.version], locations[challenger.version] = self._ensure_stored(challenger, current, locations)
            except (ConflictError, BundleError) as exc:
                self._reject(key, current, [challenger.version], _reason(exc), str(exc), desired)
                keep_challenger = True
        target = plan(champion.version, challenger.version if challenger and not keep_challenger else None, current, keep_challenger)

        roles = {role: locations[v] for role, v in zip(ROLES, target) if v}
        if current is not None and target == _triplet(current):
            outcome = self._heal(routed)
            if outcome == "idle" and roles != current.roles:
                self.routing.write(replace(current, roles=roles))
            return outcome

        target_versions = _unique(target)
        target_locations = {v: locations[v] for v in target_versions}
        load_locations = {**target_locations, **routed}
        needs_gate = [v for v in (target[0], target[1]) if v and not self._gated(v, current, shas)]

        # 2. Loaded in Triton and gated. Every currently routed version stays loaded throughout.
        results: dict[str, ParityResult] = {}
        try:
            self._ensure_loaded(load_locations)
            for v in needs_gate:
                route = locations[v]
                results[v] = check_parity(
                    self._bundle_dir(v, route),
                    self.triton.for_model(route.triton_model),
                    v,
                    tolerance=self.s.parity_tolerance,
                    shap_tolerance=self.s.shap_tolerance,
                    batch_rows=self.s.batch_rows,
                )
        except (TritonError, ParityError, BundleError) as exc:
            if current is not None:
                self._trim(load_locations, routed)
            return self._reject(key, current, needs_gate or [target[0]], _reason(exc), str(exc), desired, results)

        # 3. Routing, last.
        manifests = {
            v: shas.get(v) or (current.manifests.get(v) if current else None)
            or self.storage.manifest_sha(v, bundle_uri=locations[v].bundle_uri)
            for v in target_versions
        }
        updated_at = self.now()
        new = Routing(
            model=self.s.triton_model,
            champion=target[0],
            challenger=target[1],
            previous=target[2],
            updated_at=updated_at,
            manifests=manifests,
            champion_activated_at=updated_at if new_champion else current.champion_activated_at,
            roles=roles,
        )
        self.routing.write(new)
        self._announce(current, new, desired, results)

        # 4. Unload what is no longer routed. Failure here is harmless: routing is already correct.
        if load_locations != target_locations:
            self._trim(load_locations, target_locations)
        return "promoted"

    def publish_only(self) -> str:
        """Restore the routed repository on restart, or publish aliases on first install."""
        current = self.routing.read() if self.routing is not None else None
        if current is not None:
            locations = self._locations(current)
            for version, route in locations.items():
                expected = current.manifests.get(version)
                if not expected:
                    raise BundleError(f"no routed manifest hash for version {version}")
                try:
                    directory = self.storage.fetch_bundle(version, Path(self.s.workdir) / "bundles" / version, route=route)
                except BundleError:
                    # Restore only the exact routed artifact if a bucket was lost.
                    directory = self.source.download(self.source.by_version(version), Path(self.s.workdir) / "mlflow" / version)
                    if manifest_sha(directory) != expected:
                        raise BundleError(f"MLflow manifest differs from routing for version {version}")
                    self.storage.publish(version, directory, route=route)
                if manifest_sha(directory) != expected:
                    raise BundleError(f"stored manifest differs from routing for version {version}")
                self._dirs[version] = directory
            for model, versions, width in self._model_groups(locations):
                config = render_config(model, width, versions, self.s.triton_device)
                if self.storage.get_config(model) != config:
                    self.storage.put_config(config, model)
            self._prune_scratch()
            return "routed:" + ",".join(current.versions())

        desired = self.source.desired()
        if desired.champion is None:
            logger.warning("No champion alias on {}; nothing to publish", self.s.mlflow_model_name)
            return "no_champion"
        _, route = self._ensure_stored(desired.champion, None, {})
        if desired.challenger is not None:
            try:
                self._ensure_stored(desired.challenger, None, {desired.champion.version: route})
            except (ConflictError, BundleError) as exc:
                logger.warning("Challenger {} not published: {}", desired.challenger.version, exc)
        versions = [mv.version for mv in (desired.champion, desired.challenger) if mv]
        self._prune_scratch()
        return "published:" + ",".join(versions)

    def _prune_scratch(self) -> None:
        for sub in ("bundles", "mlflow"):
            shutil.rmtree(Path(self.s.workdir) / sub, ignore_errors=True)
        self._dirs = {}

    @staticmethod
    def _gated(version: str, current: Routing | None, shas: dict[str, str]) -> bool:
        """True when this exact manifest has already passed the gate and been routed."""
        if current is None or version not in current.manifests:
            return False
        return version not in shas or shas[version] == current.manifests[version]

    # --- steps -----------------------------------------------------------------------------------------------
    def _ensure_stored(
        self, mv: ModelVersion, current: Routing | None, locations: dict[str, ServingRoute]
    ) -> tuple[str, ServingRoute]:
        version = mv.version
        route = locations.get(version)
        uri = route.bundle_uri if route else self.storage.bundle_uri(version)
        stored = self.storage.manifest_sha(version, bundle_uri=uri)
        pinned = current.manifests.get(version) if current else None
        if route and stored and pinned == stored and self.storage.model_present(version, model=route.triton_model):
            return stored, route  # routed before, so already stored, verified and gated
        scratch = Path(self.s.workdir) / "mlflow" / version
        if stored:
            remote = self.source.fetch_manifest(mv, scratch)
            if sha256_bytes(remote) != stored or (pinned and stored != pinned):
                raise ConflictError(
                    f"version {version}: the run, stored and routed manifest hashes disagree; versions are write-once"
                )
            route = route or self._new_route(uri, int(parse_manifest(remote)["n_features"]), locations)
            if self.storage.model_present(version, model=route.triton_model):
                directory = self.storage.fetch_bundle(version, Path(self.s.workdir) / "bundles" / version, route=route)
                if manifest_sha(directory) != stored:
                    raise ConflictError(f"stored manifest changed during verification for version {version}")
                self._dirs[version] = directory
                return stored, route
        shutil.rmtree(scratch, ignore_errors=True)
        directory = self.source.download(mv, scratch)
        manifest = verify_bundle(directory)
        if pinned and manifest_sha(directory) != pinned:
            raise ConflictError(f"version {version}: the run's manifest differs from routing")
        route = route or self._new_route(uri, int(manifest["n_features"]), locations)
        sha = self.storage.publish(version, directory, route=route)
        self._dirs[version] = directory
        return sha, route

    def _locations(self, routing: Routing | None) -> dict[str, ServingRoute]:
        if routing is None:
            return {}
        return {v: routing.serving(v, self.storage.bundle_uri(v)) for v in routing.versions()}

    def _new_route(self, uri: str, width: int, locations: dict[str, ServingRoute]) -> ServingRoute:
        model = self.s.triton_model
        base = next((v for v, route in locations.items() if route.triton_model == model), None)
        if locations and (base is None or self._n_features(base, locations[base]) != width):
            model = f"{model}_width_{width}"
        return ServingRoute(model, uri)

    def _bundle_dir(self, version: str, route: ServingRoute) -> Path:
        directory = self._dirs.get(version)
        if directory is None or not directory.is_dir():
            directory = self.storage.fetch_bundle(version, Path(self.s.workdir) / "bundles" / version, route=route)
            self._dirs[version] = directory
        return directory

    def _n_features(self, version: str, route: ServingRoute) -> int:
        return int(read_manifest(self._bundle_dir(version, route))["n_features"])

    def _model_groups(self, locations: dict[str, ServingRoute]) -> list[tuple[str, list[str], int]]:
        groups: dict[str, tuple[list[str], int]] = {}
        for version, route in locations.items():
            width = self._n_features(version, route)
            versions, expected = groups.setdefault(route.triton_model, ([], width))
            if width != expected:
                raise ParityError("n_features_changed", f"{route.triton_model} has both {width} and {expected} inputs")
            versions.append(version)
        return [(model, versions, width) for model, (versions, width) in groups.items()]

    def _ensure_loaded(self, locations: dict[str, ServingRoute]) -> None:
        for model, versions, width in self._model_groups(locations):
            text = render_config(model, width, versions, self.s.triton_device)
            changed = self.storage.get_config(model) != text
            if changed:
                self.storage.put_config(text, model)
            client = self.triton.for_model(model)
            if changed or not all(client.version_ready(v) for v in versions):
                client.load()
            client.wait_ready(versions)

    def _trim(self, loaded: dict[str, ServingRoute], keep: dict[str, ServingRoute]) -> None:
        try:
            self._ensure_loaded(keep)
            extra_models = {route.triton_model for route in loaded.values()} - {route.triton_model for route in keep.values()}
            for model in extra_models:
                self.triton.for_model(model).unload()
        except (TritonError, BundleError, ParityError) as exc:
            logger.warning("Could not trim Triton to the routed versions: {}", exc)

    def _heal(self, locations: dict[str, ServingRoute]) -> str:
        """Routing already matches the aliases. Make sure Triton still serves what the routing names."""
        try:
            self._ensure_loaded(locations)
        except (TritonError, BundleError, ParityError) as exc:
            logger.warning("Triton is not serving the routed versions: {}", exc)
            return "triton_unavailable"
        return "idle"

    # --- reporting -------------------------------------------------------------------------------------------
    def _reject(self, key, current, versions, reason, detail, desired, results=None, reasons=None) -> str:
        self._cooldown[key] = self.clock() + self.s.cooldown_seconds
        self.emit(
            "model.promotion_rejected",
            model=self.s.triton_model,
            versions=list(versions),
            reason=reason,
            detail=detail,
            reasons=list(reasons) if reasons else [detail],
            routed_champion=current.champion if current else None,
            parity={v: asdict(r) for v, r in (results or {}).items()},
            decided_at=self.now(),
        )
        return "rejected"

    def _announce(self, old: Routing | None, new: Routing, desired: Desired, results: dict[str, ParityResult]) -> None:
        commits = {mv.version: mv.git_commit for mv in (desired.champion, desired.challenger) if mv}
        changes = []
        if old is None or old.champion != new.champion:
            role = "rollback" if old and new.champion == old.previous else "champion"
            changes.append((role, old.champion if old else None, new.champion))
        if (old.challenger if old else None) != new.challenger:
            changes.append(("challenger", old.challenger if old else None, new.challenger))
        for role, from_v, to_v in changes:
            route = new.serving(to_v, self.storage.bundle_uri(to_v)) if to_v else None
            manifest = read_manifest(self._bundle_dir(to_v, route)) if route else {}
            parity = results.get(to_v) if to_v else None
            self.emit(
                "model.promotion",
                model=route.triton_model if route else new.model,
                from_version=from_v,
                to_version=to_v,
                model_version=to_v,
                role=role,
                manifest_sha256=new.manifests.get(to_v) if to_v else None,
                feature_set_sha256=manifest.get("feature_set_sha256"),
                git_commit=commits.get(to_v) if to_v else None,
                parity=asdict(parity) if parity else None,
                decided_at=new.updated_at,
            )

    def _prune(self) -> None:
        root = Path(self.s.workdir)
        keep = set()
        try:
            current = self.routing.read()
            keep = set(current.versions()) if current else set()
        except Exception:
            return
        for sub in ("bundles", "mlflow"):
            base = root / sub
            if base.is_dir():
                for child in base.iterdir():
                    if child.name not in keep:
                        shutil.rmtree(child, ignore_errors=True)
        self._dirs = {v: d for v, d in self._dirs.items() if v in keep}


def _reason(exc: Exception) -> str:
    if isinstance(exc, ConflictError):
        return "manifest_conflict"
    if isinstance(exc, ParityError):
        return exc.reason
    if isinstance(exc, TritonError):
        return "triton_unavailable"
    return "bundle_invalid"


def _unique(target: tuple[str, str | None, str | None]) -> list[str]:
    return _unique_list([v for v in target if v])


def _unique_list(items: list[str]) -> list[str]:
    out: list[str] = []
    for v in items:
        if v not in out:
            out.append(v)
    return out
