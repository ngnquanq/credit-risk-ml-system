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


def test_infra_job_checks_release_image_digests():
    job = WORKFLOW[WORKFLOW.index("  infra-tools:"):WORKFLOW.index("  # ── Gate 8")]
    assert "run: make check-release-digests" in job
    # Placeholders are expected between releases, so the gate must not run on ordinary pushes.
    assert "if: startsWith(github.ref, 'refs/tags/v')" in job


def test_infra_job_renders_triton_and_knative_scoring():
    job = WORKFLOW[WORKFLOW.index("  infra-tools:"):WORKFLOW.index("  # ── Gate 8")]
    overlays = {
        "platform/ml/triton",
        "platform/ml/triton/cpu",
        "platform/ml/triton/overlays/lab",
        "platform/ml/triton/overlays/lab-cpu",
        "services/scoring/deploy",
    }
    rendered = set(re.findall(r"^\s+kubectl kustomize --load-restrictor LoadRestrictionsNone (\S+)", job, re.M))
    assert overlays <= rendered


def test_lint_contracts_job_checks_generated_portal_api_types():
    job = WORKFLOW[WORKFLOW.index("  lint-contracts:"):WORKFLOW.index("  # ── Gate 11")]
    schema = "portals/packages/api/src/schema.d.ts"
    assert (
        "npx --yes openapi-typescript@7.4.3 contracts/openapi/loan-api.json "
        f"-o {schema}\n          git diff --exit-code {schema}"
    ) in job


def test_a_missing_tool_fails_instead_of_skipping_when_required(tmp_path):
    import os
    import subprocess
    import sys

    env = {**os.environ, "PATH": str(tmp_path), "CRS_REQUIRE_TOOLS": "1"}
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:warnings", "-o", "addopts="]
    keda = "tests/unit/infra/test_keda.py"
    run = subprocess.run([*command, keda], cwd=ROOT, env=env, capture_output=True, text=True)
    assert run.returncode == 1 and "required tool missing" in run.stdout and "CRS_TOOL_MISSING kubectl" in run.stdout

    (tmp_path / "conftest.py").write_bytes(Path(__file__).with_name("conftest.py").read_bytes())
    (tmp_path / "test_optional.py").write_text(
        'import pytest\n\ndef test_optional():\n    pytest.skip("optional fixture not installed")\n',
        encoding="utf-8",
    )
    run = subprocess.run([*command, "test_optional.py"], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert run.returncode == 0 and "1 skipped" in run.stdout

    env["CRS_REQUIRE_TOOLS"] = "0"
    run = subprocess.run([*command, keda], cwd=ROOT, env=env, capture_output=True, text=True)
    assert run.returncode == 0 and "skipped" in run.stdout
