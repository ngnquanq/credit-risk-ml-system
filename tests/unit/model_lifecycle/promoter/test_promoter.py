"""The promoter against in-memory MLflow, S3, Triton and Kubernetes fakes, and a tiny synthetic bundle."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import preprocessing
from lineage_digest import dataset_digest
from promoter.bundle import MANIFEST, BundleError, sha256_bytes
from promoter.config import Settings
from promoter.mlflow_source import Desired, ModelVersion
from promoter.reconcile import Reconciler, default_gate, missing_gate
from promoter.routing import Routing, ServingRoute, plan
from promoter.storage import ConflictError, S3Storage
from promoter.triton import TritonError, render_config

SPEC = {"num_other": ["A", "B"], "num_prev_ratio": [], "num_prev_other": [], "cat": ["K"]}


# --- fakes ---------------------------------------------------------------------------------------------------------
class _Missing(Exception):
    def __init__(self):
        self.response = {"Error": {"Code": "NoSuchKey"}}


class FakeS3:
    """boto3 client surface used by S3Storage; counts writes."""

    def __init__(self):
        self.objects: dict[tuple[str, str], bytes] = {}
        self.writes = 0

    def get_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise _Missing()
        data = self.objects[(Bucket, Key)]
        return {"Body": type("B", (), {"read": lambda self, d=data: d})()}

    def upload_file(self, path, Bucket, Key):
        self.writes += 1
        self.objects[(Bucket, Key)] = Path(path).read_bytes()

    def put_object(self, Bucket, Key, Body):
        self.writes += 1
        self.objects[(Bucket, Key)] = Body


def reference_model(matrix: np.ndarray, shift: float = 0.0):
    margin = matrix.astype(np.float64).sum(axis=1)
    p = 1 / (1 + np.exp(-margin)) + shift
    return np.stack([1 - p, p], axis=1), np.concatenate([matrix, np.zeros((len(matrix), 1))], axis=1)


class FakeTriton:
    def __init__(self, s3: FakeS3, model="credit_risk"):
        self.s3 = s3
        self.model = model
        self.models = {model: self}
        self.loaded: set[str] = set()
        self.shift: dict[str, float] = {}
        self.down = False
        self.fail_load = False
        self.loads = 0
        self.infers = 0

    def _check(self):
        if self.down:
            raise TritonError("connection refused")

    def for_model(self, model):
        if model not in self.models:
            self.models[model] = FakeTriton(self.s3, model)
        return self.models[model]

    def load(self):
        self._check()
        if self.fail_load:
            raise TritonError("load failed")
        self.loads += 1
        text = self.s3.objects[("triton-models", f"{self.model}/config.pbtxt")].decode()
        self.loaded = set(re.search(r"versions: \[([^\]]*)\]", text).group(1).replace(" ", "").split(","))
        self.width = int(re.search(r"dims: \[ (\d+) \]", text).group(1))

    def unload(self):
        self.loaded.clear()

    def version_ready(self, version):
        self._check()
        return version in self.loaded

    def wait_ready(self, versions):
        self._check()
        missing = [v for v in versions if v not in self.loaded]
        if missing:
            raise TritonError(f"not ready: {missing}")

    def infer(self, version, matrix):
        self._check()
        self.infers += 1
        if version not in self.loaded:
            raise TritonError(f"v{version} not loaded")
        assert matrix.shape[1] == self.width
        return reference_model(matrix, self.shift.get(version, 0.0))


class FakeSource:
    def __init__(self, root: Path):
        self.root = root
        self.bundles: dict[str, Path] = {}
        self.unapproved: set[str] = set()
        self.champion: str | None = None
        self.challenger: str | None = None
        self.training_frames: dict[str, Path] = {}
        self.dataset_digests: dict[str, str] = {}
        self.frozen_uris: dict[str, str] = {}

    def add(self, version: str, n_features: int = 3, seed: int | None = None) -> Path:
        self.bundles[version] = make_bundle(
            self.root / f"run{version}", seed if seed is not None else int(version), n_features,
        )
        return self.bundles[version]

    def _mv(self, v):
        return None if v is None else ModelVersion(
            version=v, run_id=f"run{v}", git_commit=f"commit{v}",
            tags={"validation.approved": "false" if v in self.unapproved else "true",
                  **({"dataset_digest": self.dataset_digests[v]} if v in self.dataset_digests else {})},
            metrics={"validation.auc": 0.8},
        )

    def by_version(self, version):
        return self._mv(version)

    def desired(self):
        return Desired(self._mv(self.champion), self._mv(self.challenger))

    def download(self, version, dest):
        shutil.copytree(self.bundles[version.version], dest, dirs_exist_ok=True)
        return dest

    def fetch_manifest(self, version, dest):
        return (self.bundles[version.version] / MANIFEST).read_bytes()

    def add_training_frame(self, version: str, frame: pd.DataFrame) -> str:
        path = self.root / f"run{version}" / "staging" / "training.parquet"
        path.parent.mkdir(parents=True, exist_ok=True)
        frame.to_parquet(path, index=False)
        self.training_frames[version] = path
        self.dataset_digests[version] = dataset_digest(frame)
        return self.dataset_digests[version]

    def fetch_training_frame(self, version, dest):
        dest.mkdir(parents=True, exist_ok=True)
        target = dest / "training.parquet"
        shutil.copyfile(self.training_frames[version.version], target)
        return target

    def mark_frozen_extract(self, version, uri):
        self.frozen_uris[version.version] = uri


class FakeRouting:
    def __init__(self):
        self.value: Routing | None = None
        self.fail_next_write = False

    def read(self):
        return self.value

    def write(self, routing):
        if self.fail_next_write:
            self.fail_next_write = False
            raise RuntimeError("API server unavailable")
        self.value = routing


def fake_gate(tags, metrics, thresholds):
    reasons = []
    if tags.get("validation.approved") != "true":
        reasons.append("validation.approved is not true")
    if metrics.get("validation.auc", 0) < thresholds.get("min_auc", 0):
        reasons.append("validation.auc below threshold")
    return not reasons, reasons


def make_bundle(directory: Path, seed: int, n_features: int = 3) -> Path:
    directory.mkdir(parents=True)
    rng = np.random.default_rng(seed)
    frame = pd.DataFrame({"A": rng.normal(size=40), "B": rng.normal(size=40), "K": rng.choice(["x", "y"], size=40)})
    spec = {**SPEC, "num_other": SPEC["num_other"][:n_features - 1]}
    params = preprocessing.fit(frame, spec)
    order = params["feature_order"]
    matrix = preprocessing.transform(params, frame)
    proba, _ = reference_model(matrix)
    golden = frame.copy()
    for i, column in enumerate(order):
        golden["x__" + column] = matrix[:, i]
    golden["proba"] = proba[:, 1]
    golden["margin"] = matrix.astype(np.float64).sum(axis=1)
    golden.to_parquet(directory / "golden.parquet", index=False)
    (directory / "xgboost.ubj").write_bytes(f"booster-{seed}".encode())
    (directory / "preprocess.json").write_text(json.dumps(params, sort_keys=True))
    (directory / "feature_order.json").write_text(json.dumps(order))
    (directory / "reason_map.json").write_text("{}")
    (directory / "feast_metadata.yaml").write_text(f"seed: {seed}\n")
    (directory / "score_bins.json").write_text('{"n_bins": 2}')
    (directory / "validation.json").write_text(f'{{"seed": {seed}}}')
    names = ("xgboost.ubj", "preprocess.json", "feature_order.json", "reason_map.json", "feast_metadata.yaml", "golden.parquet",
             "score_bins.json", "validation.json")
    manifest = {
        "bundle_schema_version": 1,
        "feature_set_sha256": f"fs{seed}",
        "preprocess_params_sha256": preprocessing.params_digest(params),
        "xgboost_version": "test",
        "n_features": len(order),
        "golden_rows": len(golden),
        "files": {n: sha256_bytes((directory / n).read_bytes()) for n in names},
    }
    (directory / MANIFEST).write_text(json.dumps(manifest, indent=2, sort_keys=True))
    return directory


class World:
    def __init__(self, tmp_path: Path):
        self.tmp = tmp_path
        self.s3 = FakeS3()
        self.source = FakeSource(tmp_path / "mlflow")
        self.triton = FakeTriton(self.s3)
        self.routing = FakeRouting()
        self.events: list[tuple[str, dict]] = []
        self.settings = Settings(workdir=str(tmp_path / "work"), triton_device="cpu", cooldown_seconds=0)
        self.new_reconciler()

    def new_reconciler(self):
        storage = S3Storage("credit_risk", "triton-models", "model-bundles", client=self.s3)
        self.storage = storage
        self.reconciler = Reconciler(
            self.settings, self.source, storage, self.triton, self.routing,
            emit=lambda event, **f: self.events.append((event, f)),
            now=lambda: "2026-01-01T00:00:00Z",
            gate=fake_gate,
        )

    def run(self):
        return self.reconciler.run_once()

    def named(self, event):
        return [f for e, f in self.events if e == event]

    def versions_in_config(self):
        text = self.s3.objects[("triton-models", "credit_risk/config.pbtxt")].decode()
        return re.search(r"versions: \[([^\]]*)\]", text).group(1).replace(" ", "").split(",")


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    for v in ("1", "2", "3"):
        w.source.add(v)
    return w


# --- tests ---------------------------------------------------------------------------------------------------------
def test_first_promotion_stores_loads_gates_then_routes(world):
    world.source.champion = "1"
    assert world.run() == "promoted"
    r = world.routing.value
    assert (r.champion, r.challenger, r.previous) == ("1", None, None)
    assert r.manifests["1"] == sha256_bytes((world.source.bundles["1"] / MANIFEST).read_bytes())
    assert ("triton-models", "credit_risk/1/xgboost.ubj") in world.s3.objects
    assert ("model-bundles", "credit_risk/1/manifest.json") in world.s3.objects
    assert ("model-bundles", "credit_risk/1/golden.parquet") in world.s3.objects
    # every file the manifest lists is copied, not a fixed list
    assert ("model-bundles", "credit_risk/1/score_bins.json") in world.s3.objects
    assert ("model-bundles", "credit_risk/1/validation.json") in world.s3.objects
    assert world.versions_in_config() == ["1"]
    (event,) = world.named("model.promotion")
    assert event["role"] == "champion" and event["from_version"] is None and event["to_version"] == "1"
    assert event["git_commit"] == "commit1" and event["feature_set_sha256"] == "fs1"
    assert event["parity"]["rows"] == 40 and event["parity"]["max_abs_diff"] <= 1e-5
    assert world.named("model.promotion_rejected") == []


def test_lineage_digest_is_frozen_before_new_champion_is_routed(world):
    expected = world.source.add_training_frame(
        "1", pd.DataFrame({"A": [1.0, 2.0], "TARGET": [0, 1]})
    )
    world.source.champion = "1"
    assert world.run() == "promoted"
    key = ("model-bundles", "credit_risk/1/lineage/training.parquet")
    assert key in world.s3.objects
    assert world.source.frozen_uris["1"] == "s3://model-bundles/credit_risk/1/lineage/training.parquet"
    assert any(event["dataset_digest"] == expected for event in world.named("model.lineage_frozen"))


def test_lineage_mismatch_rejects_champion_without_routing(world):
    world.source.add_training_frame("1", pd.DataFrame({"A": [1.0], "TARGET": [0]}))
    world.source.dataset_digests["1"] = "sha256:incorrect"
    world.source.champion = "1"
    assert world.run() == "rejected"
    assert world.routing.value is None
    assert ("model-bundles", "credit_risk/1/lineage/training.parquet") not in world.s3.objects
    assert world.named("model.promotion_rejected")[-1]["reason"] == "lineage_failed"


def test_strict_lineage_blocks_new_legacy_candidate_but_keeps_routed_champion(world):
    world.source.champion = "1"
    assert world.run() == "promoted"
    world.settings = Settings(workdir=str(world.tmp / "work"), triton_device="cpu", cooldown_seconds=0,
                              strict_lineage=True)
    world.new_reconciler()

    # Restart/heal of the exact already-routed legacy version remains compatible.
    assert world.run() == "idle"
    world.source.champion = "2"
    assert world.run() == "rejected"
    assert world.routing.value.champion == "1"
    assert world.named("model.promotion_rejected")[-1]["reason"] == "lineage_missing"


def test_second_cycle_with_nothing_to_do_changes_nothing(world):
    world.source.champion = "1"
    world.run()
    writes, loads, events = world.s3.writes, world.triton.loads, len(world.events)
    assert world.run() == "idle"
    assert (world.s3.writes, world.triton.loads, len(world.events)) == (writes, loads, events)


def test_challenger_is_added_and_gated(world):
    world.source.champion = "1"
    world.run()
    world.source.challenger = "2"
    assert world.run() == "promoted"
    r = world.routing.value
    assert (r.champion, r.challenger, r.previous) == ("1", "2", None)
    assert sorted(world.versions_in_config()) == ["1", "2"]
    assert [e["role"] for e in world.named("model.promotion")][-1] == "challenger"


def test_mixed_width_promotion_and_rollback_preserve_serving_routes(world):
    # A deployed routing.json from before roles were added still uses the existing model and bundle.
    world.source.champion = "1"
    assert world.run() == "promoted"
    legacy = json.loads(world.routing.value.to_json())
    del legacy["roles"]
    world.routing.value = Routing.from_json(json.dumps(legacy))
    world.new_reconciler()

    world.source.add("4", n_features=2)
    world.source.challenger = "4"
    assert world.run() == "promoted"
    legacy_route = ServingRoute("credit_risk", "s3://model-bundles/credit_risk/1")
    new_route = ServingRoute("credit_risk_width_2", "s3://model-bundles/credit_risk/4")
    assert world.routing.value.roles == {"champion": legacy_route, "challenger": new_route}
    assert world.triton.loaded == {"1"}
    new_model = world.triton.for_model(new_route.triton_model)
    assert new_model.loaded == {"4"} and new_model.infers > 0
    assert world.triton.width == 3 and new_model.width == 2

    world.source.champion, world.source.challenger = "4", "1"
    assert world.run() == "promoted"
    assert world.routing.value.roles == {"champion": new_route, "challenger": legacy_route, "previous": legacy_route}
    assert Routing.from_json(world.routing.value.to_json()) == world.routing.value

    world.s3.objects.clear()
    world.new_reconciler()
    assert world.reconciler.publish_only() == "routed:4,1"
    assert ("triton-models", "credit_risk_width_2/4/xgboost.ubj") in world.s3.objects
    assert ("model-bundles", "credit_risk/4/manifest.json") in world.s3.objects

    world.source.champion, world.source.challenger = "1", "4"
    assert world.run() == "promoted"
    assert world.routing.value.roles == {"champion": legacy_route, "challenger": new_route, "previous": new_route}
    assert world.named("model.promotion")[-2]["role"] == "rollback"


def test_champion_switch_sets_previous_and_keeps_the_old_one_loaded(world):
    world.source.champion = "1"
    world.run()
    world.source.champion = "2"
    world.run()
    r = world.routing.value
    assert (r.champion, r.previous) == ("2", "1")
    assert sorted(world.versions_in_config()) == ["1", "2"]
    assert world.triton.loaded == {"1", "2"}
    last = world.named("model.promotion")[-1]
    assert (last["role"], last["from_version"], last["to_version"]) == ("champion", "1", "2")


def test_a_third_champion_drops_the_oldest_version_from_triton_but_not_from_storage(world):
    world.source.champion = "1"
    world.run()
    world.source.champion = "2"
    world.run()
    world.source.champion = "3"
    world.run()
    assert (world.routing.value.champion, world.routing.value.previous) == ("3", "2")
    assert world.triton.loaded == {"2", "3"}
    assert ("triton-models", "credit_risk/1/xgboost.ubj") in world.s3.objects


def test_rollback_is_immediate_and_needs_no_triton_work(world):
    world.source.champion = "1"
    world.run()
    world.source.champion = "2"
    world.run()
    loads, infers = world.triton.loads, world.triton.infers
    world.source.champion = "1"
    assert world.run() == "promoted"
    r = world.routing.value
    assert (r.champion, r.previous) == ("1", "2")
    assert (world.triton.loads, world.triton.infers) == (loads, infers)
    last = world.named("model.promotion")[-1]
    assert (last["role"], last["from_version"], last["to_version"], last["parity"]) == ("rollback", "2", "1", None)


def test_restart_after_upload_but_before_routing_completes_without_reuploading(world):
    world.source.champion = "1"
    world.routing.fail_next_write = True
    with pytest.raises(RuntimeError):
        world.run()
    assert world.routing.value is None
    writes = world.s3.writes
    world.new_reconciler()  # a new process: no memory of the first one
    assert world.run() == "promoted"
    assert world.routing.value.champion == "1"
    assert world.s3.writes == writes  # nothing uploaded twice
    assert len(world.named("model.promotion")) == 1


def test_restart_with_a_half_uploaded_version_finishes_it(world):
    world.source.champion = "1"
    bundle = world.source.bundles["1"]
    world.s3.objects[("triton-models", "credit_risk/1/xgboost.ubj")] = (bundle / "xgboost.ubj").read_bytes()
    world.s3.objects[("model-bundles", "credit_risk/1/preprocess.json")] = (bundle / "preprocess.json").read_bytes()
    assert world.run() == "promoted"
    assert ("model-bundles", "credit_risk/1/manifest.json") in world.s3.objects


def test_a_file_that_does_not_match_the_manifest_is_rejected_and_nothing_is_stored(world):
    world.source.champion = "1"
    (world.source.bundles["1"] / "xgboost.ubj").write_bytes(b"tampered")
    assert world.run() == "rejected"
    (event,) = world.named("model.promotion_rejected")
    assert event["reason"] == "bundle_invalid" and "xgboost.ubj" in event["detail"]
    assert world.routing.value is None
    assert world.s3.objects == {}


def test_a_stored_version_with_a_different_manifest_is_never_overwritten(world):
    world.source.champion = "1"
    world.run()
    stored = dict(world.s3.objects)
    world.source.add("9", seed=99)
    world.source.bundles["1"] = world.source.bundles["9"]  # MLflow now serves other content under version 1
    world.routing.value = None  # forget routing so the version is looked at again
    world.new_reconciler()
    assert world.run() == "rejected"
    assert world.named("model.promotion_rejected")[-1]["reason"] == "manifest_conflict"
    assert {k: v for k, v in world.s3.objects.items() if k[1] != "credit_risk/config.pbtxt"} == {
        k: v for k, v in stored.items() if k[1] != "credit_risk/config.pbtxt"
    }


def test_parity_failure_rejects_and_leaves_routing_and_triton_as_they_were(world):
    world.source.champion = "1"
    world.run()
    before = world.routing.value
    world.triton.shift["2"] = 1e-3
    world.source.champion = "2"
    assert world.run() == "rejected"
    (event,) = world.named("model.promotion_rejected")
    assert event["reason"] == "probability_mismatch" and "0.001" in event["detail"]
    assert world.routing.value == before
    assert world.versions_in_config() == ["1"]
    assert world.triton.loaded == {"1"}


def test_the_parity_tolerance_is_configurable(world):
    world.source.champion = "1"
    world.run()
    world.triton.shift["2"] = 1e-3
    world.source.champion = "2"
    world.settings = Settings(**{**world.settings.__dict__, "parity_tolerance": 2e-3})
    world.new_reconciler()
    assert world.run() == "promoted"
    assert world.named("model.promotion")[-1]["parity"]["max_abs_diff"] == pytest.approx(1e-3, abs=1e-6)


def test_a_golden_matrix_the_serving_preprocessing_cannot_reproduce_is_rejected(world):
    bundle = world.source.bundles["1"]
    golden = pd.read_parquet(bundle / "golden.parquet")
    golden.loc[0, "x__A"] += 1.0
    golden.to_parquet(bundle / "golden.parquet", index=False)
    manifest = json.loads((bundle / MANIFEST).read_text())
    manifest["files"]["golden.parquet"] = sha256_bytes((bundle / "golden.parquet").read_bytes())
    (bundle / MANIFEST).write_text(json.dumps(manifest))
    world.source.champion = "1"
    assert world.run() == "rejected"
    assert world.named("model.promotion_rejected")[0]["reason"] == "preprocessing_mismatch"
    assert world.routing.value is None


def test_triton_down_leaves_routing_alone(world):
    world.source.champion = "1"
    world.run()
    before = world.routing.value
    world.triton.down = True
    world.source.champion = "2"
    assert world.run() == "rejected"
    assert world.named("model.promotion_rejected")[0]["reason"] == "triton_unavailable"
    assert world.routing.value == before


def test_a_failing_load_is_rejected(world):
    world.source.champion = "1"
    world.triton.fail_load = True
    assert world.run() == "rejected"
    assert world.routing.value is None


def test_a_rejected_target_is_not_retried_during_the_cooldown(world):
    world.settings = Settings(**{**world.settings.__dict__, "cooldown_seconds": 60.0})
    now = [0.0]
    world.new_reconciler()
    world.reconciler.clock = lambda: now[0]
    world.source.champion = "1"
    world.triton.down = True
    assert world.run() == "rejected"
    world.triton.down = False
    assert world.run() == "cooldown"
    now[0] = 61.0
    assert world.run() == "promoted"


def test_a_bad_challenger_does_not_block_a_champion_switch(world):
    world.source.champion = "1"
    world.run()
    world.source.champion = "2"
    world.source.challenger = "3"
    (world.source.bundles["3"] / "xgboost.ubj").write_bytes(b"tampered")
    assert world.run() == "promoted"
    r = world.routing.value
    assert (r.champion, r.challenger, r.previous) == ("2", None, "1")
    assert world.named("model.promotion_rejected")[0]["versions"] == ["3"]


def test_removing_the_challenger_alias_clears_it(world):
    world.source.champion = "1"
    world.source.challenger = "2"
    world.run()
    world.source.challenger = None
    world.run()
    assert world.routing.value.challenger is None
    assert world.named("model.promotion")[-1]["to_version"] is None


def test_without_a_champion_alias_nothing_happens(world):
    assert world.run() == "no_champion"
    assert world.routing.value is None and world.s3.objects == {}


def test_a_restarted_triton_pod_is_given_its_versions_back(world):
    world.source.champion = "1"
    world.run()
    world.triton.loaded = set()
    assert world.run() == "idle"
    assert world.triton.loaded == {"1"}


# --- pure pieces ---------------------------------------------------------------------------------------------------
def test_plan_keeps_previous_until_the_champion_changes():
    cur = Routing("credit_risk", "2", None, "1", "t", {})
    assert plan("2", "3", cur) == ("2", "3", "1")
    assert plan("1", None, cur) == ("1", None, "2")
    assert plan("2", "2", cur) == ("2", None, "1")
    assert plan("1", "5", cur, keep_challenger=True) == ("1", None, "2")


def test_config_lists_exactly_the_given_versions_and_the_feature_widths():
    text = render_config("credit_risk", 7, ["8", "7", "7"], "gpu")
    assert "versions: [7, 8]" in text and "dims: [ 7 ]" in text and "dims: [ 8 ]" in text
    assert "KIND_GPU" in text and 'backend: "fil"' in text and "xgboost_ubj" in text
    assert "KIND_CPU" in render_config("credit_risk", 7, ["7"], "cpu")
    with pytest.raises(ValueError):
        render_config("credit_risk", 7, [], "cpu")


def test_routing_json_round_trip_matches_the_contract():
    r = Routing("credit_risk", "7", "8", "6", "2026-01-01T00:00:00Z", {"7": "a", "8": "b", "6": "c"})
    assert json.loads(r.to_json()) == {
        "model": "credit_risk", "champion": "7", "challenger": "8", "previous": "6",
        "updated_at": "2026-01-01T00:00:00Z", "manifests": {"7": "a", "8": "b", "6": "c"},
        "champion_activated_at": None,
        "roles": {},
    }
    assert Routing.from_json(r.to_json()) == r


# --- validation gate -----------------------------------------------------------------------------------------------
def test_an_unapproved_champion_is_rejected_before_anything_is_stored(world):
    world.source.champion = "1"
    world.source.unapproved.add("1")
    assert world.run() == "rejected"
    (event,) = world.named("model.promotion_rejected")
    assert event["reason"] == "validation_failed" and event["reasons"] == ["validation.approved is not true"]
    assert world.routing.value is None and world.s3.objects == {}


def test_thresholds_reach_the_gate(world):
    world.settings = Settings(**{**world.settings.__dict__, "validation_thresholds": {"min_auc": 0.9}})
    world.new_reconciler()
    world.source.champion = "1"
    assert world.run() == "rejected"
    assert world.named("model.promotion_rejected")[0]["reasons"] == ["validation.auc below threshold"]


def test_a_failing_gate_leaves_the_current_champion_routed(world):
    world.source.champion = "1"
    world.run()
    before = world.routing.value
    world.source.champion = "2"
    world.source.unapproved.add("2")
    assert world.run() == "rejected"
    assert world.routing.value == before


def test_the_gate_does_not_apply_to_a_challenger(world):
    world.source.champion = "1"
    world.source.challenger = "2"
    world.source.unapproved.add("2")
    assert world.run() == "promoted"
    assert world.routing.value.challenger == "2"


def test_without_the_validation_module_every_champion_is_refused(world):
    assert missing_gate({}, {}, {}) == (False, ["validation gate not installed"])
    world.reconciler.gate = missing_gate
    world.source.champion = "1"
    assert world.run() == "rejected"
    assert world.named("model.promotion_rejected")[0]["reasons"] == ["validation gate not installed"]
    assert callable(default_gate())


def test_default_gate_turns_configured_thresholds_into_the_gate_type():
    # VALIDATION_THRESHOLDS is a JSON mapping; the real gate needs a Thresholds object.
    gate = default_gate()
    assert gate is not missing_gate
    tags = {"validation.approved": "true", "registry.version": "1"}  # version 1 is grandfathered from the dual key
    metrics = {"val_auc": 0.72, "val_mean_pred": 0.08, "val_observed_rate": 0.08}
    assert gate(tags, metrics, {})[0] is True
    ok, reasons = gate(tags, metrics, {"min_auc": 0.75})
    assert ok is False and any(r.startswith("auc_below_min") for r in reasons)
    with pytest.raises(ValueError):
        gate(tags, metrics, {"min_aux": 0.75})


# --- publish-only (the Triton init container) ------------------------------------------------------------------------
def test_publish_only_stores_aliased_versions_without_touching_triton_or_routing(world):
    world.source.champion, world.source.challenger = "1", "2"
    assert world.reconciler.publish_only() == "published:1,2"
    for v in ("1", "2"):
        assert ("triton-models", f"credit_risk/{v}/xgboost.ubj") in world.s3.objects
        assert ("model-bundles", f"credit_risk/{v}/manifest.json") in world.s3.objects
    assert world.triton.loads == 0 and world.triton.infers == 0
    assert world.routing.value is None


def test_publish_only_is_a_no_op_when_the_versions_are_present(world):
    world.source.champion = "1"
    world.reconciler.publish_only()
    writes = world.s3.writes
    assert world.reconciler.publish_only() == "published:1"
    assert world.s3.writes == writes


def test_publish_only_republishes_a_version_whose_model_object_was_lost(world):
    world.source.champion = "1"
    world.reconciler.publish_only()
    del world.s3.objects[("triton-models", "credit_risk/1/xgboost.ubj")]
    assert world.reconciler.publish_only() == "published:1"
    assert ("triton-models", "credit_risk/1/xgboost.ubj") in world.s3.objects


def test_publish_only_fails_when_the_stored_manifest_differs_from_the_run(world):
    world.source.champion = "1"
    world.reconciler.publish_only()
    world.source.bundles["1"] = make_bundle(world.tmp / "other", 99)  # same version, different content
    with pytest.raises(ConflictError):
        world.reconciler.publish_only()


def test_publish_only_fails_on_a_bundle_that_does_not_verify(world):
    world.source.champion = "1"
    (world.source.bundles["1"] / "xgboost.ubj").write_bytes(b"tampered")
    with pytest.raises(BundleError):
        world.reconciler.publish_only()
    assert not any(k[0] == "triton-models" for k in world.s3.objects)


def test_publish_only_skips_a_bad_challenger_but_not_a_bad_champion(world):
    world.source.champion, world.source.challenger = "1", "2"
    (world.source.bundles["2"] / "xgboost.ubj").write_bytes(b"tampered")
    assert world.reconciler.publish_only() == "published:1,2"
    assert ("triton-models", "credit_risk/1/xgboost.ubj") in world.s3.objects
    assert ("triton-models", "credit_risk/2/xgboost.ubj") not in world.s3.objects


def test_publish_only_without_a_champion_succeeds_and_stores_nothing(world):
    assert world.reconciler.publish_only() == "no_champion"
    assert world.s3.objects == {}


def test_publish_only_entrypoint_retries_until_the_bucket_exists(world, monkeypatch):
    from promoter import main as promoter_main

    world.source.champion = "1"
    real_upload = world.s3.upload_file
    calls = {"n": 0}

    def flaky_upload(path, Bucket, Key):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise RuntimeError("NoSuchBucket")  # the bucket is created while the init container retries
        real_upload(path, Bucket, Key)

    world.s3.upload_file = flaky_upload
    monkeypatch.setattr(promoter_main, "build_publisher", lambda settings: world.reconciler)
    sleeps: list[float] = []
    assert promoter_main.publish_only(world.settings, ["--attempts", "5", "--backoff", "1"], sleep=sleeps.append) == 0
    assert sleeps == [1.0, 2.0]
    assert ("triton-models", "credit_risk/1/xgboost.ubj") in world.s3.objects


def test_publish_only_entrypoint_gives_up_with_a_non_zero_exit(world, monkeypatch):
    from promoter import main as promoter_main

    world.source.champion = "1"
    (world.source.bundles["1"] / "xgboost.ubj").write_bytes(b"tampered")
    monkeypatch.setattr(promoter_main, "build_publisher", lambda settings: world.reconciler)
    assert promoter_main.publish_only(world.settings, ["--attempts", "3", "--backoff", "0"], sleep=lambda s: None) == 1


@pytest.mark.parametrize("name", ["reason_map.json", "feast_metadata.yaml"])
def test_scoring_monitoring_and_promotion_reject_missing_required_file(world, name):
    from monitoring.bundles import DirBundleStore, load_bins
    from promoter.bundle import verify_bundle
    from scoring.bundles import BundleRejected, load_bundle

    bundle = world.source.bundles["1"]
    manifest = json.loads((bundle / MANIFEST).read_text())
    del manifest["files"][name]
    (bundle / name).unlink()
    raw = json.dumps(manifest).encode()
    (bundle / MANIFEST).write_bytes(raw)
    store_root = world.tmp / "shared"
    store_root.mkdir()
    shutil.copytree(bundle, store_root / "1")
    store = DirBundleStore(str(store_root))

    with pytest.raises(BundleError, match=name):
        verify_bundle(bundle)
    with pytest.raises(BundleRejected, match=name):
        load_bundle(store, "1", sha256_bytes(raw))
    with pytest.raises(BundleError, match=name):
        load_bins(store, "1", sha256_bytes(raw))
    world.source.champion = "1"
    assert world.run() == "rejected"
    assert world.routing.read() is None


@pytest.mark.parametrize("name", ["score_bins.json", "feature_bins.json"])
def test_shared_legacy_bundle_and_tampered_bins(world, name):
    from monitoring.bundles import DirBundleStore, load_bins
    from promoter.bundle import verify_bundle
    from scoring.bundles import BundleRejected, load_bundle

    store_root = world.tmp / "shared"
    store_root.mkdir()
    bundle = shutil.copytree(world.source.bundles["1"], store_root / "1")
    manifest = json.loads((bundle / MANIFEST).read_text())
    del manifest["bundle_schema_version"]
    raw = json.dumps(manifest).encode()
    (bundle / MANIFEST).write_bytes(raw)
    store = DirBundleStore(str(store_root))
    assert verify_bundle(bundle) == manifest
    assert load_bundle(store, "1", sha256_bytes(raw)).feature_bins is None
    assert load_bins(store, "1", sha256_bytes(raw)) == ({"n_bins": 2}, None)

    if name == "feature_bins.json":
        features = b'{"features": {}}'
        (bundle / name).write_bytes(features)
        manifest["files"][name] = sha256_bytes(features)
        raw = json.dumps(manifest).encode()
        (bundle / MANIFEST).write_bytes(raw)
    (bundle / name).write_text('{"changed": true}')
    with pytest.raises(BundleError, match=name):
        verify_bundle(bundle)
    with pytest.raises(BundleRejected, match=name):
        load_bundle(store, "1", sha256_bytes(raw))
    with pytest.raises(BundleError, match=name):
        load_bins(store, "1", sha256_bytes(raw))
    with pytest.raises(BundleError, match="routed manifest digest"):
        load_bins(store, "1", "0" * 64)


def test_parity_rejects_an_empty_golden_fixture(world):
    from promoter.parity import ParityError, check_parity

    bundle = world.source.bundles["1"]
    golden = bundle / "golden.parquet"
    pd.read_parquet(golden).iloc[:0].to_parquet(golden, index=False)
    with pytest.raises(ParityError, match="empty_golden"):
        check_parity(bundle, world.triton, "1", tolerance=1e-5, shap_tolerance=1e-5)
    assert world.triton.infers == 0


def test_routing_preserves_champion_activation_on_shadow_changes_and_updates_on_rollback(world):
    world.source.champion = "1"
    assert world.run() == "promoted"
    assert world.routing.read().champion_activated_at == "2026-01-01T00:00:00Z"
    world.source.challenger = "2"
    world.reconciler.now = lambda: "2026-01-02T00:00:00Z"
    assert world.run() == "promoted"
    assert world.routing.read().champion_activated_at == "2026-01-01T00:00:00Z"
    world.source.champion, world.source.challenger = "2", None
    assert world.run() == "promoted"
    world.source.champion = "1"
    world.reconciler.now = lambda: "2026-01-03T00:00:00Z"
    assert world.run() == "promoted"
    assert world.routing.read().champion_activated_at == "2026-01-03T00:00:00Z"


def test_restart_restores_missing_storage_from_exact_routed_version(world):
    world.source.champion = "1"
    assert world.run() == "promoted"
    old_route = world.routing.read()
    world.source.champion = "2"
    world.s3.objects.clear()
    world.new_reconciler()
    assert world.reconciler.publish_only() == "routed:1"
    assert world.storage.manifest_sha("1") == old_route.manifests["1"]
    assert world.storage.manifest_sha("2") is None
    assert world.versions_in_config() == ["1"]


@pytest.mark.parametrize(("image", "pythonpath"), [("promoter", "/app"), ("pipeline", "/opt/credit-risk")])
def test_images_using_lineage_digest_copy_the_package(image, pythonpath):
    root = Path(__file__).resolve().parents[4]
    lines = (root / "services" / "model-lifecycle" / image / "Dockerfile").read_text().splitlines()
    assert f"COPY libs/lineage_digest {pythonpath}/lineage_digest" in lines
    assert any(line.startswith("ENV ") and f"PYTHONPATH={pythonpath}" in line.split() for line in lines)


def test_the_serving_champions_auc_is_handed_to_the_gate_when_a_tolerance_is_configured(world):
    seen = []

    def spy(tags, metrics, thresholds):
        seen.append(dict(metrics))
        return True, []

    world.source.champion = "1"
    world.run()
    world.settings = Settings(workdir=str(world.tmp / "work"), triton_device="cpu", cooldown_seconds=0,
                              validation_thresholds={"max_auc_regression": 0.01})
    world.new_reconciler()
    world.reconciler.gate = spy
    world.source.champion = "2"
    world.run()
    assert seen and seen[-1]["reference_val_auc"] is None  # FakeSource carries no val_auc, so the gate would refuse
    assert "reference_val_auc" in seen[-1]


def test_no_reference_is_read_when_no_tolerance_is_configured(world):
    seen = []

    def spy(tags, metrics, thresholds):
        seen.append(dict(metrics))
        return True, []

    world.source.champion = "1"
    world.run()
    world.reconciler.gate = spy
    world.source.champion = "2"
    world.run()
    assert seen and "reference_val_auc" not in seen[-1]
