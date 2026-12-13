"""Test environment automation (P4): scripts parse, make targets exist with help, prod is refused, the e2e summary judges sample outputs."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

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


@pytest.mark.parametrize(("ip", "port"), [("192.168.42.8", 9200), ("10.23.45.67", 9300)])
def test_helpers_read_lab_endpoint_defaults_offline(tmp_path, ip, port):
    scripts = tmp_path / "scripts/test-env"
    scripts.mkdir(parents=True)
    shutil.copy(SCRIPTS / "lib.sh", scripts)
    (scripts / "lab-endpoint.env").write_text(f"LAB_EMULATOR_IP={ip}\nLAB_EMULATOR_PORT={port}\n")
    emulator = tmp_path / "infra/emulator"
    emulator.mkdir(parents=True)
    shutil.copy(ROOT / "infra/emulator/run.sh", emulator)
    docker = tmp_path / "docker"
    docker.write_text('#!/bin/sh\nif [ "$1" = inspect ]; then echo true; fi\n')
    docker.chmod(0o755)
    env = {"HOME": str(tmp_path), "PATH": f"{tmp_path}:{os.defpath}"}
    url = f"https://{ip}:{port}"

    status = subprocess.check_output(["bash", emulator / "run.sh", "status"], cwd=tmp_path, env=env, text=True)
    assert status.strip() == f"running {url}"
    config = subprocess.check_output(
        ["bash", "-c", '. "$1"; emulator_env; printf "%s\\n" "$AWS_ENDPOINT_URL" "$AWS_CA_BUNDLE"',
         "bash", scripts / "lib.sh"], cwd=tmp_path, env=env, text=True,
    )
    assert config.splitlines() == [url, f"{tmp_path}/crs-logs/p0/emulator-home/{port}/ca.pem"]


def test_shell_namespace_loops_use_inventory():
    inventory = ROOT / "platform/config/namespaces/kustomization.yaml"
    namespaces = set(yaml.safe_load(inventory.read_text())["resources"])
    paths = [*(ROOT / "scripts").rglob("*.sh"), *(ROOT / "make").rglob("*.mk")]
    for path in paths:
        source = path.read_text().replace("\\\n", " ")
        for match in re.finditer(r"\bfor\s+(\w+)\s+in\s+([^;\n]+);\s*do\b", source):
            variable, items = match.groups()
            body = source[match.end():].partition("done")[0]
            if variable in {"ns", "namespace", "namespaces"}:
                used = set(items.split())
            else:
                expansion = re.search(rf"\$+\{{{variable}%%([/:])\*\}}", body)
                if not expansion:
                    continue
                delimiter = expansion.group(1)
                used = {item.split(delimiter, 1)[0] for item in items.split()}
            assert used <= namespaces, f"{path.relative_to(ROOT)} uses unknown namespaces {sorted(used - namespaces)}"


@pytest.mark.parametrize("target", TARGETS)
def test_make_target_has_help_text(target):
    assert re.search(rf"^{target}: ## \S.+$", MAKEFILE, re.MULTILINE), target
    assert f".PHONY: {target}\n" in MAKEFILE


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
        assert "flink-resubmit.sh" not in text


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
    facts = dict(api_flow_text=GOOD_FLOW, api_flow_rc=0, applications=1, decision_rows=[1], feature_ready_delta=1, dlq_delta=0, stream_events=True,
                 pii="ok", triton_source="s3", triton_ready=["credit_risk"])
    return e2e_summary.build_summary(**{**facts, **over})


def test_summary_passes_on_a_clean_run():
    result = _summary()
    assert result["passed"] and all(c["ok"] for c in result["checks"]) and len(result["checks"]) == 7


@pytest.mark.parametrize("over,failed", [
    ({"api_flow_text": BAD_FLOW, "api_flow_rc": 1}, "api_flow"),
    ({"decision_rows": [2]}, "one_automated_decision_per_application"),
    ({"decision_rows": []}, "one_automated_decision_per_application"),
    ({"feature_ready_delta": 2}, "feature_ready_equals_applications"),
    ({"stream_events": False}, "synthetic_application_on_feature_and_scoring_topics"),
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
             "dlq.txt": "0", "stream_events.txt": "ok", "pii.txt": "ok", "triton_source.txt": "s3", "triton_index.json": TRITON}
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    run = lambda: subprocess.run([sys.executable, str(SCRIPTS / "e2e_summary.py"), "summary", "--dir", str(tmp_path)], capture_output=True, text=True)  # noqa: E731
    ok = run()
    assert ok.returncode == 0 and json.loads(ok.stdout)["passed"] is True
    (tmp_path / "dlq.txt").write_text("3")
    bad = run()
    assert bad.returncode == 1 and json.loads(bad.stdout)["passed"] is False


@pytest.fixture
def stubbed_startup(tmp_path):
    """An isolated Make project using the real entry points and a fake lab toolchain."""
    work = tmp_path / "repo"
    (work / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "Makefile", work)
    shutil.copytree(ROOT / "make", work / "make")
    shutil.copytree(SCRIPTS, work / "scripts/test-env")
    shutil.copy(ROOT / "scripts/wait-cdc-connector.sh", work / "scripts")
    for target in ("eks-oss", "aws-managed"):
        (work / "infra/terraform/targets" / target).mkdir(parents=True)
        rendered_dir = work / "platform/targets" / target / "rendered"
        rendered_dir.mkdir(parents=True)
        (rendered_dir / "target-config.env").touch()
    (work / "platform/targets/eks-oss/scripts").mkdir()
    prepare = work / "platform/targets/eks-oss/scripts/emulator-prepare.sh"
    prepare.write_text('echo "prepare $KUBECONFIG" >> "$TRACE"\n')
    emulator_script = work / "infra/emulator/run.sh"
    emulator_script.parent.mkdir()
    emulator_script.write_text('echo "emulator $*" >> "$TRACE"\n')
    emulator = tmp_path / "emulator"
    emulator.mkdir()
    (emulator / "ca.pem").write_text("test CA")
    (emulator / "emulator_credentials").write_text("synthetic credentials")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "stub"
    stub.write_text(f"""#!{sys.executable}
import json
import os
import pathlib
import sys

tool = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
config = pathlib.Path(os.environ["KUBECONFIG"])
with open(os.environ["TRACE"], "a") as trace:
    print(tool, *args, file=trace)
if tool == "minikube":
    if "status" in args:
        print("Running/Running")
    elif "update-context" in args:
        config.write_text("https://test-cluster:8443")
    else:
        sys.exit("unexpected minikube command")
elif tool == "kubectl":
    if args[0] == "--context=mlops":
        print(os.environ["CONFIGURED_SERVER"])
    elif args[:2] == ["config", "view"]:
        key = args[-1]
        print("mlops" if key == "jsonpath={{.clusters[0].name}}" else
              "" if "skip-tls" in key else config.read_text())
    elif args[:2] == ["config", "set-cluster"]:
        config.write_text("https://invalid.invalid")
    elif args[:2] == ["config", "current-context"]:
        print("mlops")
    else:
        assert config.read_text() == "https://test-cluster:8443", config
        if "--raw" in args and "/connectors/" in args[-1]:
            print(json.dumps({{"connector": {{"state": "RUNNING"}},
                               "tasks": [{{"state": os.environ["CONNECT_TASK"]}}]}}))
        elif "jsonpath={{.data.CDC_CONNECTOR_NAME}}" in args:
            print("postgres-application-connector")
        elif "create" in args and any("cdc-role-job" in arg for arg in args):
            print("job.batch/cdc-role-test")
elif tool == "terraform":
    if "apply" in args:
        assert os.environ["AWS_CA_BUNDLE"] == str(pathlib.Path(os.environ["EMULATOR_STATE_DIR"]) / "ca.pem")
    if "output" in args:
        print("{{}}")
elif tool == "aws":
    assert args[:2] == ["s3", "ls"]
    print("registry.db")
elif tool == "test-python":
    if "render_outputs.py" in args:
        sys.stdin.read()
    elif args[0] == "-c" and "import boto3" not in args[1]:
        os.execv({sys.executable!r}, [{sys.executable!r}, *args])
""")
    stub.chmod(0o700)
    for name in ("kubectl", "minikube", "terraform", "aws", "test-python", "sleep"):
        (bin_dir / name).symlink_to(stub)
    home = tmp_path / "home"
    home.mkdir()
    unrelated = tmp_path / "other-kubeconfig"
    unrelated.write_text("https://unrelated-cluster")
    trace = tmp_path / "trace"
    trace.touch()

    def run(target, *args, server="https://test-cluster:8443", task="RUNNING"):
        trace.write_text("")
        result = subprocess.run(
            [shutil.which("make"), "-s", target, "TARGET=aws-managed", "SKIP_ESO=1",
             f"PYTHON={bin_dir / 'test-python'}", f"KUBECONFIG={unrelated}", *args],
            cwd=work, capture_output=True, text=True,
            env={"PATH": f"{bin_dir}:{os.defpath}", "HOME": str(home), "TRACE": str(trace),
                 "EMULATOR_STATE_DIR": str(emulator), "CONFIGURED_SERVER": server, "CONNECT_TASK": task},
        )
        assert unrelated.read_text() == "https://unrelated-cluster"
        return result, trace.read_text()

    return run, emulator, prepare


def test_managed_startup_uses_shared_apply_ca_and_pinned_context(stubbed_startup):
    run, emulator, _ = stubbed_startup
    result, trace = run("test-env-up", "CONFIRM_KAFKA_SWITCH=1")
    assert result.returncode == 0 and "test-env-up finished" in result.stdout, result.stderr
    assert "minikube status -p mlops" in trace and "minikube start" not in trace
    assert "kubectl --context=mlops config view --minify --flatten --raw" in trace
    assert f"-var msk_ca_certificate_file={emulator}/ca.pem" in trace
    assert f"-var ca_bundle={emulator}/ca.pem" in trace
    assert trace.count("terraform apply ") == 1
    assert trace.count("prepare ") == 2
    assert trace.index("get --raw=/readyz") < trace.index("emulator start")
    assert trace.index("terraform apply ") < trace.index("prepare ")


@pytest.mark.parametrize(("args", "message"), [
    ([], "CONFIRM_KAFKA_SWITCH=1"),
    (["CONFIRM_KAFKA_SWITCH=0"], "CONFIRM_KAFKA_SWITCH=1"),
    (["CONFIRM_KAFKA_SWITCH=1", "TEST_ENV_RESET_PII=1"], "PII reset is disabled"),
])
def test_startup_requires_confirmation_and_refuses_unverified_pii_reset(stubbed_startup, args, message):
    run, _, _ = stubbed_startup
    result, trace = run("test-env-up", *args)
    assert result.returncode == 2 and message in result.stderr
    assert not trace


def test_managed_startup_checks_shared_helper_before_terraform(stubbed_startup):
    run, _, prepare = stubbed_startup
    prepare.unlink()
    result, trace = run("test-env-up", "CONFIRM_KAFKA_SWITCH=1")
    assert result.returncode != 0 and "helper is missing" in result.stderr
    assert not trace


def test_mismatched_minikube_server_fails_before_writes(stubbed_startup):
    run, _, _ = stubbed_startup
    result, trace = run("test-env-up", "CONFIRM_KAFKA_SWITCH=1", server="https://unrelated-cluster")
    assert result.returncode != 0 and "server does not match Minikube profile" in result.stderr
    assert "kubectl --request-timeout" not in trace
    assert "emulator start" not in trace and "terraform " not in trace and " exec " not in trace


def test_managed_cdc_waits_in_order_for_roles_registration_and_task_health(stubbed_startup):
    run, _, _ = stubbed_startup
    result, trace = run("k8s-target-aws-managed", "CONFIRM_KAFKA_SWITCH=1")
    assert result.returncode == 0, result.stderr
    steps = [
        "wait -n data-services --for=condition=complete job.batch/cdc-role-test",
        "rollout status deployment/debezium-connect",
        "apply -f platform/foundation/integration/cdc/02-connector-init.yaml",
        "wait -n data-services --for=condition=complete job/cdc-connector-init",
        "/connectors/postgres-application-connector/status",
    ]
    positions = [trace.index(step) for step in steps]
    assert positions == sorted(positions)
    failed, _ = run("k8s-target-aws-managed", "CONFIRM_KAFKA_SWITCH=1", task="FAILED")
    assert failed.returncode != 0 and "did not reach RUNNING with all tasks" in failed.stderr


def test_broker_probe_matches_the_smoke_application_only():
    from types import SimpleNamespace
    from broker_probe import matches_application

    def message(key=None, value=None):
        return SimpleNamespace(key=lambda: key, value=lambda: value)

    assert matches_application(message(key=b"synthetic"), "synthetic")
    assert matches_application(message(value=b'{"data":{"sk_id_curr":"synthetic"}}'), "synthetic")
    assert not matches_application(message(value=b'{"data":{"sk_id_curr":"unrelated"}}'), "synthetic")
    assert not matches_application(message(value=b"invalid"), "synthetic")


def test_flink_requires_both_named_running_jobs_for_the_active_broker():
    from flink_jobs import missing_jobs

    jobs = [
        {"name": "cdc-application-etl", "state": "RUNNING"},
        {"name": "bureau-aggregation-etl", "state": "FAILED"},
        {"name": "unrelated", "state": "RUNNING"},
    ]
    assert missing_jobs(jobs) == {"bureau-aggregation-etl"}
    jobs[1]["state"] = "RUNNING"
    assert missing_jobs(jobs) == set()
    assert missing_jobs(jobs, "aws-managed") == {"cdc-application-etl", "bureau-aggregation-etl"}
    for job in jobs[:2]:
        job["name"] += "-aws-managed"
    assert missing_jobs(jobs, "aws-managed") == set()


def _run_flink_jobs(monkeypatch, capsys, behaviour):
    import flink_jobs

    def fake_run(*args, **kwargs):
        return behaviour()

    monkeypatch.setattr(flink_jobs.subprocess, "run", fake_run)
    monkeypatch.setattr("sys.argv", ["flink_jobs.py"])
    code = flink_jobs.main()
    return code, capsys.readouterr().out


def test_flink_jobs_reports_an_unreachable_jobmanager_separately(monkeypatch, capsys):
    import subprocess

    def unreachable():
        raise subprocess.CalledProcessError(1, "kubectl")

    code, out = _run_flink_jobs(monkeypatch, capsys, unreachable)
    assert code == 2  # distinct from 1 (jobs missing), so status.sh and e2e.sh can say which it is
    assert "unreachable" in out


def test_flink_jobs_names_the_missing_job_and_accepts_both_running(monkeypatch, capsys):
    import json
    from types import SimpleNamespace

    def reply(states):
        return SimpleNamespace(stdout=json.dumps({"jobs": [
            {"name": "cdc-application-etl", "state": states[0]},
            {"name": "bureau-aggregation-etl", "state": states[1]},
        ]}))

    code, out = _run_flink_jobs(monkeypatch, capsys, lambda: reply(("RUNNING", "FAILED")))
    assert code == 1 and "bureau-aggregation-etl" in out and "unreachable" not in out
    code, out = _run_flink_jobs(monkeypatch, capsys, lambda: reply(("RUNNING", "RUNNING")))
    assert code == 0


def test_managed_startup_runs_the_provenance_check_secret_write_and_flink_check(stubbed_startup):
    """The Python stub exits 0 for every script, so assert from the trace that each step was really invoked."""
    run, _, _ = stubbed_startup
    result, trace = run("test-env-up", "CONFIRM_KAFKA_SWITCH=1")
    assert result.returncode == 0, result.stderr
    lines = [line for line in trace.splitlines() if line.startswith("test-python ")]
    provenance = [i for i, line in enumerate(lines) if "check-render-provenance.py" in line]
    assert len(provenance) == 2, lines  # the aws-managed render directory and the eks-oss one
    assert all("--target aws-managed" in lines[i] and "--env test" in lines[i] for i in provenance)
    assert any("same-outputs-as" in lines[i] for i in provenance)
    assert any("put_secrets.py" in line for line in lines)
    assert any("flink_jobs.py" in line for line in lines)
