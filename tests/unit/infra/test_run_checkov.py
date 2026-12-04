"""Regression tests for scripts/run_checkov.py Kustomize isolation helpers."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location("run_checkov", ROOT / "scripts" / "run_checkov.py")
run_checkov = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(run_checkov)


def test_unique_prefix_separates_overlays_sharing_trailing_segments(tmp_path):
    first = tmp_path / "api" / "prod"
    second = tmp_path / "consumers" / "prod"
    first.mkdir(parents=True)
    second.mkdir(parents=True)

    collide = lambda _path, _meta: "/targets/eks-oss/prod"  # noqa: E731
    p1 = run_checkov.unique_prefix(collide, str(first), {})
    p2 = run_checkov.unique_prefix(collide, str(second), {})
    assert p1.startswith("/targets/eks-oss/prod/")
    assert p2.startswith("/targets/eks-oss/prod/")
    assert p1 != p2
    assert run_checkov.unique_prefix(lambda _p, _m: None, str(first), {}) is None


def test_isolated_run_resets_stale_kustomize_runner_state():
    seen = []

    class FakeRunner:
        def __init__(self):
            self.potentialBases = ["stale"]
            self.potentialOverlays = ["stale"]
            self.kustomizeProcessedFolderAndMeta = {"stale": {}}
            self.kustomizeFileMappings = {"stale": "x"}
            self.target_folder_path = "/tmp/already-deleted"

        def run(self, root_folder):
            seen.append((
                root_folder,
                list(self.potentialBases),
                list(self.potentialOverlays),
                dict(self.kustomizeProcessedFolderAndMeta),
                dict(self.kustomizeFileMappings),
                self.target_folder_path,
            ))
            return "ok"

    FakeRunner.run = run_checkov.make_isolated_run(FakeRunner.run)
    runner = FakeRunner()
    assert runner.run("portals") == "ok"
    assert seen == [("portals", [], [], {}, {}, "")]
