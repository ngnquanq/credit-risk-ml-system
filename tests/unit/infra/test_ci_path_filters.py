"""A change to anything the tests read must start the Tests workflow (L5-08)."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = (ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")


def _paths(event: str) -> set[str]:
    block = re.search(rf"^  {event}:\n(.*?)(?=^  \w|^env:)", WORKFLOW, re.S | re.M).group(1)
    return set(re.findall(r'^      - "([^"]+)"', block.split("paths:", 1)[1], re.M))


def test_push_and_pull_request_filters_are_the_same():
    assert _paths("push") == _paths("pull_request")


def test_every_input_the_tests_read_is_covered():
    wanted = {"services/**", "contracts/**", "libs/**", "scripts/**", "platform/**", "infra/**", "make/**", "Makefile",
              "docs/**", "README.md", "ml_data_mart/**", "portals/**", "tests/**", "pyproject.toml"}
    assert wanted <= _paths("push")


def test_hosted_full_suite_and_make_check_run_the_same_test_scope():
    scope = "tests/unit tests/integration services/warehouse-orchestration/tests"
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    check = makefile[makefile.index("\ncheck:"):].split("\n\n", 1)[0]
    assert scope in check
    assert re.search(re.escape("pytest " + scope), WORKFLOW)
    assert "ruff check --select F services/loan-api/src services tests scripts" in check
    assert "ruff check --select F services/loan-api/src services tests scripts" in WORKFLOW
    assert "git diff --exit-code contracts/" in check and "git diff --exit-code contracts/" in WORKFLOW


def test_infra_job_installs_pinned_tools_and_fails_on_skips():
    assert "CRS_REQUIRE_TOOLS" in WORKFLOW
    job = WORKFLOW[WORKFLOW.index("  infra-tools:"):WORKFLOW.index("  # ── Gate 8")]
    assert re.search(r"version: v\d+\.\d+\.\d+", job) and re.search(r"terraform_version: \d+\.\d+\.\d+", job)


def test_a_missing_tool_fails_instead_of_skipping_when_required(tmp_path):
    import os
    import subprocess
    import sys

    env = {**os.environ, "PATH": "/usr/bin:/bin", "CRS_REQUIRE_TOOLS": "1"}
    run = subprocess.run([sys.executable, "-m", "pytest", "tests/unit/infra/test_keda.py", "-q", "-p", "no:warnings", "-o", "addopts="],
                         cwd=ROOT, env=env, capture_output=True, text=True)
    assert run.returncode != 0 and "required tool missing" in run.stdout
    env["CRS_REQUIRE_TOOLS"] = "0"
    run = subprocess.run([sys.executable, "-m", "pytest", "tests/unit/infra/test_keda.py", "-q", "-p", "no:warnings", "-o", "addopts="],
                         cwd=ROOT, env=env, capture_output=True, text=True)
    assert run.returncode == 0
