"""One reconcile cycle: make Triton and the routing ConfigMap match the MLflow aliases, or change nothing.

Stateless: everything it needs is in MLflow (desired), the buckets and the routing ConfigMap (actual). A crash at any
point is repaired by the next cycle, because each step checks what already exists before it acts and never overwrites a
version folder. The routing ConfigMap is written last, only after every version it names is loaded and has passed parity.
"""

from __future__ import annotations

import shutil
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from loguru import logger

from promoter.bundle import BundleError, manifest_sha, sha256_bytes, verify_bundle
from promoter.config import Settings
from promoter.mlflow_source import Desired, ModelVersion, Source
from promoter.parity import ParityError, ParityResult, check_parity
from promoter.routing import Routing, RoutingStore, plan
from promoter.storage import ConflictError, Storage
from promoter.triton import Triton, TritonError, render_config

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
            ok, reasons = self.gate({**champion.tags, "registry.version": champion.version}, dict(champion.metrics), dict(self.s.validation_thresholds))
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
        try:
            shas[champion.version] = self._ensure_stored(champion, current)
        except (ConflictError, BundleError) as exc:
            return self._reject(key, current, [champion.version], _reason(exc), str(exc), desired)
        keep_challenger = False
        if challenger is not None:
            try:
                shas[challenger.version] = self._ensure_stored(challenger, current)
            except (ConflictError, BundleError) as exc:
                self._reject(key, current, [challenger.version], _reason(exc), str(exc), desired)
                keep_challenger = True
        target = plan(champion.version, challenger.version if challenger and not keep_challenger else None, current, keep_challenger)

        if current is not None and target == _triplet(current):
            return self._heal(current)

        target_versions = _unique(target)
        load_set = _unique_list([*target_versions, *(current.versions() if current else [])])
        needs_gate = [v for v in (target[0], target[1]) if v and not self._gated(v, current, shas)]

        # 2. Loaded in Triton and gated. Every currently routed version stays loaded throughout.
        results: dict[str, ParityResult] = {}
        try:
            n_features = self._n_features(target[0])
            for v in load_set:
                if self._n_features(v) != n_features:
                    raise ParityError(
                        "n_features_changed",
                        f"version {v} has {self._n_features(v)} features, {target[0]} has {n_features}; "
                        "one config.pbtxt serves one input width, so a new feature set needs a new model name",
                    )
            self._ensure_loaded(load_set, n_features)
            for v in needs_gate:
                results[v] = check_parity(
                    self._bundle_dir(v),
                    self.triton,
                    v,
                    tolerance=self.s.parity_tolerance,
                    shap_tolerance=self.s.shap_tolerance,
                    batch_rows=self.s.batch_rows,
                )
        except (TritonError, ParityError, BundleError) as exc:
            if current is not None:
                self._restore(current)
            return self._reject(key, current, needs_gate or [target[0]], _reason(exc), str(exc), desired, results)

        # 3. Routing, last.
        manifests = {v: shas.get(v) or (current.manifests.get(v) if current else None) or self.storage.manifest_sha(v) for v in target_versions}
        updated_at = self.now()
        new = Routing(
            model=self.s.triton_model,
            champion=target[0],
            challenger=target[1],
            previous=target[2],
            updated_at=updated_at,
            manifests=manifests,
            champion_activated_at=updated_at if new_champion else current.champion_activated_at,
        )
        self.routing.write(new)
        self._announce(current, new, desired, results)

        # 4. Unload what is no longer routed. Failure here is harmless: routing is already correct.
        if set(load_set) != set(target_versions):
            try:
                self._ensure_loaded(target_versions, n_features)
            except TritonError as exc:
                logger.warning("Could not trim Triton to the routed versions: {}", exc)
        return "promoted"

    def publish_only(self) -> str:
        """Restore the routed repository on restart, or publish aliases on first install."""
        current = self.routing.read() if self.routing is not None else None
        if current is not None:
            widths = {}
            for version in current.versions():
                expected = current.manifests.get(version)
                if not expected:
                    raise BundleError(f"no routed manifest hash for version {version}")
                try:
                    directory = self.storage.fetch_bundle(version, Path(self.s.workdir) / "bundles" / version)
                except BundleError:
                    # Restore only the exact routed artifact if a bucket was lost.
                    directory = self.source.download(self.source.by_version(version), Path(self.s.workdir) / "mlflow" / version)
                    if manifest_sha(directory) != expected:
                        raise BundleError(f"MLflow manifest differs from routing for version {version}")
                    self.storage.publish(version, directory)
                if manifest_sha(directory) != expected:
                    raise BundleError(f"stored manifest differs from routing for version {version}")
                self._dirs[version] = directory
                widths[version] = self._n_features(version)
            width = widths[current.champion]
            if any(n != width for n in widths.values()):
                raise BundleError("routed versions disagree on model input width")
            if self.storage.get_config() is None:
                self.storage.put_config(self._config(current.versions(), width))
            self._prune_scratch()
            return "routed:" + ",".join(current.versions())

        desired = self.source.desired()
        if desired.champion is None:
            logger.warning("No champion alias on {}; nothing to publish", self.s.mlflow_model_name)
            return "no_champion"
        self._ensure_stored(desired.champion, None)
        if desired.challenger is not None:
            try:
                self._ensure_stored(desired.challenger, None)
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
    def _ensure_stored(self, mv: ModelVersion, current: Routing | None) -> str:
        stored = self.storage.manifest_sha(mv.version)
        if current and stored and current.manifests.get(mv.version) == stored and self.storage.model_present(mv.version):
            return stored  # routed before, so already stored, verified and gated
        scratch = Path(self.s.workdir) / "mlflow" / mv.version
        if stored and self.storage.model_present(mv.version):
            remote = self.source.fetch_manifest(mv, scratch)
            if sha256_bytes(remote) != stored:
                raise ConflictError(
                    f"version {mv.version}: the run's manifest differs from the one already stored (sha256 {stored[:12]}); "
                    "versions are write-once"
                )
            directory = self.storage.fetch_bundle(mv.version, Path(self.s.workdir) / "bundles" / mv.version)
            if manifest_sha(directory) != stored:
                raise ConflictError(f"stored manifest changed during verification for version {mv.version}")
            self._dirs[mv.version] = directory
            return stored
        shutil.rmtree(scratch, ignore_errors=True)
        directory = self.source.download(mv, scratch)
        verify_bundle(directory)
        sha = self.storage.publish(mv.version, directory)
        self._dirs[mv.version] = directory
        return sha

    def _bundle_dir(self, version: str) -> Path:
        directory = self._dirs.get(version)
        if directory is None or not directory.is_dir():
            directory = self.storage.fetch_bundle(version, Path(self.s.workdir) / "bundles" / version)
            self._dirs[version] = directory
        return directory

    def _manifest(self, version: str) -> dict:
        from promoter.bundle import read_manifest

        return read_manifest(self._bundle_dir(version))

    def _n_features(self, version: str) -> int:
        return int(self._manifest(version)["n_features"])

    def _config(self, versions, n_features: int) -> str:
        return render_config(self.s.triton_model, n_features, versions, self.s.triton_device)

    def _ensure_loaded(self, versions: list[str], n_features: int) -> None:
        text = self._config(versions, n_features)
        changed = self.storage.get_config() != text
        if changed:
            self.storage.put_config(text)
        if changed or not all(self.triton.version_ready(v) for v in versions):
            self.triton.load()
        self.triton.wait_ready(versions)

    def _restore(self, current: Routing) -> None:
        try:
            self._ensure_loaded(current.versions(), self._n_features(current.champion))
        except (TritonError, BundleError) as exc:
            logger.warning("Could not restore Triton to the routed versions: {}", exc)

    def _heal(self, current: Routing) -> str:
        """Routing already matches the aliases. Make sure Triton still serves what the routing names."""
        try:
            self._ensure_loaded(current.versions(), self._n_features(current.champion))
        except TritonError as exc:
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
            manifest = self._manifest(to_v) if to_v else {}
            parity = results.get(to_v) if to_v else None
            self.emit(
                "model.promotion",
                model=new.model,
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
