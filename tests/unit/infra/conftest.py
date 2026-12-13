"""Shared Kustomize sources for tests that render synthetic Terraform outputs."""
import os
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


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """With CRS_REQUIRE_TOOLS=1 (the infrastructure CI job) a check skipped for a missing tool fails instead.

    A green run must mean the render and Terraform checks ran, not that the runner lacked kubectl or terraform.
    """
    outcome = yield
    report = outcome.get_result()
    if os.environ.get("CRS_REQUIRE_TOOLS") != "1" or not report.skipped:
        return
    reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else str(report.longrepr)
    if reason.removeprefix("Skipped: ").startswith("CRS_TOOL_MISSING "):
        report.outcome = "failed"
        report.longrepr = f"required tool missing (CRS_REQUIRE_TOOLS=1): {reason}"
