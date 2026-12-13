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
