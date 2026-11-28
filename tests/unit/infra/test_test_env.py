"""Test environment automation (P4): scripts parse, make targets exist with help, prod is refused, the e2e summary judges sample outputs."""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts/test-env"
MAKEFILE = (ROOT / "make/test-env.mk").read_text()
sys.path.insert(0, str(SCRIPTS))

import e2e_summary  # noqa: E402

TARGETS = ["test-env-up", "test-env-e2e", "test-env-status", "test-env-down"]
GOOD_FLOW = "PASS  one\nPASS  two\n      application id 11111111-2222-4333-8444-555555555555\n\n2 of 2 checks passed\napplication 11111111-2222-4333-8444-555555555555\n"
BAD_FLOW = "PASS  one\nFAIL  submission with random documents  (status 500)\n\n1 of 2 checks passed\n"
TRITON = json.dumps([{"name": "credit_risk", "version": "1", "state": "READY"}, {"name": "challenger", "state": "UNAVAILABLE"}])


@pytest.mark.parametrize("script", sorted(p.name for p in SCRIPTS.glob("*.sh")))
def test_scripts_parse(script):
    subprocess.run(["bash", "-n", str(SCRIPTS / script)], check=True)


@pytest.mark.parametrize("target", TARGETS)
def test_make_target_has_help_text(target):
    assert re.search(rf"^{target}: ## \S.+$", MAKEFILE, re.MULTILINE), target
    assert target in re.search(r"^\.PHONY:(.*)$", MAKEFILE, re.MULTILINE).group(1)


def test_make_targets_do_not_redefine_existing_ones():
    main = (ROOT / "Makefile").read_text()
    for target in TARGETS:
        assert not re.search(rf"^{target}:", main, re.MULTILINE)


def test_no_auto_approve_path_for_prod():
    up = (SCRIPTS / "up.sh").read_text()
    assert up.count("-auto-approve") == 1
    assert "-var-file=test.tfvars" in up and "prod.tfvars" not in up
    assert "require_test_env" in up and "require_test_env" in (SCRIPTS / "e2e.sh").read_text()
    for path in [*SCRIPTS.glob("*.sh"), *SCRIPTS.glob("*.py"), ROOT / "make/test-env.mk"]:
        assert "auto-approve" not in path.read_text() or path.name == "up.sh"
    assert "prod" in (SCRIPTS / "lib.sh").read_text()


def test_prod_is_refused():
    result = subprocess.run(["bash", str(SCRIPTS / "up.sh")], env={"ENV": "prod", "PATH": "/usr/bin:/bin", "HOME": "/tmp"}, capture_output=True, text=True)
    assert result.returncode == 2 and "ENV=test" in result.stderr


def test_unknown_target_is_refused():
    result = subprocess.run(["bash", str(SCRIPTS / "up.sh")], env={"TARGET": "nope", "PATH": "/usr/bin:/bin", "HOME": "/tmp"}, capture_output=True, text=True)
    assert result.returncode == 2 and "TARGET must be" in result.stderr


def test_flink_is_never_submitted_by_the_scripts():
    for path in SCRIPTS.glob("*.sh"):
        text = path.read_text()
        assert not re.search(r"\bflink run\s", text)
        assert "flink-resubmit.sh" not in text.replace("bash ~/crs-logs/lt2/flink-resubmit.sh", "")


def test_e2e_stops_before_submitting_when_flink_is_idle():
    e2e = (SCRIPTS / "e2e.sh").read_text()
    assert e2e.index("flink_user_step") < e2e.index("api_flow_identity.sh\" up")
    assert "trap cleanup EXIT" in e2e and 'api_flow_identity.sh" down' in e2e


def test_parse_api_flow():
    ok = e2e_summary.parse_api_flow(GOOD_FLOW)
    assert (ok["passed"], ok["total"], ok["complete"]) == (2, 2, True)
    assert ok["application_id"] == "11111111-2222-4333-8444-555555555555"
    bad = e2e_summary.parse_api_flow(BAD_FLOW)
    assert bad["failed"] == ["submission with random documents  (status 500)"] and bad["application_id"] is None


def test_parse_triton_index():
    assert e2e_summary.parse_triton_index(TRITON) == ["credit_risk"]
    assert e2e_summary.parse_triton_index("not json") == []


def _summary(**over):
    facts = dict(api_flow_text=GOOD_FLOW, api_flow_rc=0, applications=1, decision_rows=[1], feature_ready_delta=1, dlq_delta=0,
                 pii="ok", triton_source="s3", triton_ready=["credit_risk"])
    return e2e_summary.build_summary(**{**facts, **over})


def test_summary_passes_on_a_clean_run():
    result = _summary()
    assert result["passed"] and all(c["ok"] for c in result["checks"]) and len(result["checks"]) == 6


@pytest.mark.parametrize("over,failed", [
    ({"api_flow_text": BAD_FLOW, "api_flow_rc": 1}, "api_flow"),
    ({"decision_rows": [2]}, "one_automated_decision_per_application"),
    ({"decision_rows": []}, "one_automated_decision_per_application"),
    ({"feature_ready_delta": 2}, "feature_ready_equals_applications"),
    ({"dlq_delta": 1}, "no_new_enrichment_dlq"),
    ({"pii": "HTTP 500"}, "pii_readable_through_api"),
    ({"triton_source": "other"}, "triton_model_from_s3"),
    ({"triton_ready": []}, "triton_model_from_s3"),
])
def test_summary_fails_on_each_broken_check(over, failed):
    result = _summary(**over)
    assert not result["passed"]
    assert [c["name"] for c in result["checks"] if not c["ok"]] == [failed]


def test_summary_cli_exit_code(tmp_path):
    files = {"api_flow.out": GOOD_FLOW, "api_flow.rc": "0", "apps.txt": "1", "decision_rows.txt": "1\n", "feature_ready.txt": "1",
             "dlq.txt": "0", "pii.txt": "ok", "triton_source.txt": "s3", "triton_index.json": TRITON}
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    run = lambda: subprocess.run([sys.executable, str(SCRIPTS / "e2e_summary.py"), "summary", "--dir", str(tmp_path)], capture_output=True, text=True)  # noqa: E731
    ok = run()
    assert ok.returncode == 0 and json.loads(ok.stdout)["passed"] is True
    (tmp_path / "dlq.txt").write_text("3")
    bad = run()
    assert bad.returncode == 1 and json.loads(bad.stdout)["passed"] is False
