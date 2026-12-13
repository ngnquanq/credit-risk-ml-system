"""Shared Kustomize sources for tests that render synthetic Terraform outputs."""
from pathlib import Path
import shutil

import pytest

ROOT = Path(__file__).resolve().parents[3]


def copy_overlay_sources(source, destination):
    ignored = shutil.ignore_patterns("rendered", "__pycache__", ".env", ".env.*", "terraform.tfstate*")
    for directory in ("platform", "services", "contracts", "portals"):
        shutil.copytree(source / directory, destination / directory, ignore=ignored)


@pytest.fixture(scope="module")
def overlay_targets(tmp_path_factory):
    work = tmp_path_factory.mktemp("kustomize")
    copy_overlay_sources(ROOT, work)
    return work / "platform/targets"
