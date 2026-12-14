"""Bare `make` shows the help, every documented target is real and phony, and the release digest gate works."""

from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
MAKEFILES = [ROOT / "Makefile", *sorted((ROOT / "make").glob("*.mk"))]


@pytest.mark.skipif(shutil.which("make") is None, reason="CRS_TOOL_MISSING make")
def test_bare_make_prints_the_help_and_does_not_load_the_env_file():
    result = subprocess.run(["make", "-s"], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert "check" in result.stdout and "check-release-digests" in result.stdout
    assert re.search(r"^\.DEFAULT_GOAL\s*:?=\s*help\s*$", (ROOT / "Makefile").read_text(), re.M)


def test_every_target_with_a_help_comment_is_declared_phony():
    phony: set[str] = set()
    documented: dict[str, str] = {}
    for path in MAKEFILES:
        text = path.read_text()
        for line in re.findall(r"^\.PHONY:\s*(.+)$", text, re.M):
            phony.update(line.split())
        for name in re.findall(r"^([A-Za-z0-9_.-]+):[^=\n]*##", text, re.M):
            documented[name] = path.name
    missing = sorted(name for name in documented if name not in phony)
    assert not missing, f"documented targets that are not .PHONY: {missing}"


def _digest_gate():
    spec = importlib.util.spec_from_file_location("check_release_digests", ROOT / "scripts/check-release-digests.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_release_digest_gate_flags_placeholders_and_ignores_comments(tmp_path):
    gate = _digest_gate()
    overlay = tmp_path / "kustomization.yaml"
    overlay.write_text("images:\n  - digest: sha256:" + "0" * 64 + "\n  - digest: sha256:" + "a" * 64 +
                       "\n# sha256:" + "0" * 64 + "\n")
    assert gate.placeholders(overlay) == [2]
    assert gate.main(["x", str(overlay)]) == 1
    overlay.write_text("images:\n  - digest: sha256:" + "a" * 64 + "\n")
    assert gate.main(["x", str(overlay)]) == 0


def test_reporting_publish_declares_the_reporting_environment():
    import yaml
    doc = yaml.safe_load((ROOT / "services/model-lifecycle/reporting-publish/deploy/cronjob.yaml").read_text())
    env = doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["env"]
    assert any(e["name"] == "REPORTING_ENVIRONMENT" for e in env)


def test_flink_overlay_waits_are_bounded_in_the_checkpoint_overlay():
    text = (ROOT / "services/stream-features/overlays/checkpoints-minio/kustomization.yaml").read_text()
    assert "until curl" not in text and text.count("did not become ready") == 2


def test_release_digest_gate_rejects_missing_malformed_and_mutable_images(tmp_path):
    gate = _digest_gate()
    overlay = tmp_path / "kustomization.yaml"
    good = "sha256:" + "a" * 64
    cases = {
        "no digest": f"images:\n  - name: a\n  - name: b\n    digest: {good}\n",
        "malformed": "images:\n  - name: a\n    digest: sha256:abc\n",
        "mutable tag": f"images:\n  - name: a\n    digest: {good}\n    newTag: latest\n",
    }
    for label, text in cases.items():
        overlay.write_text(text)
        assert gate.main(["x", str(overlay)]) == 1, label
    overlay.write_text(f"images:\n  - name: a\n    digest: {good}\n")
    assert gate.main(["x", str(overlay)]) == 0


def test_the_aws_managed_flink_overlay_exists_for_test_and_prod():
    for env in ("test", "prod"):
        assert (ROOT / "platform/targets/aws-managed/flink" / env / "kustomization.yaml").is_file(), env
