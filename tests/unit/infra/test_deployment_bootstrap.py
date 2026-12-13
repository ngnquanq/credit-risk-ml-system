"""Local regression checks for the deployment command entry points."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
import yaml

from conftest import copy_overlay_sources

ROOT = Path(__file__).resolve().parents[3]


def test_bare_make_lists_documented_commands_and_every_command_is_phony(tmp_path):
    stub = tmp_path / "kubectl"
    stub.write_text("#!/bin/sh\nexit 97\n")
    stub.chmod(0o700)
    env = {"PATH": f"{tmp_path}:{os.defpath}", "HOME": str(tmp_path)}
    default = subprocess.check_output(["make"], cwd=ROOT, env=env, text=True)
    assert default == subprocess.check_output(["make", "help"], cwd=ROOT, env=env, text=True)
    assert "k8s-audit " in default and "test-env-up " in default
    for path in (ROOT / "Makefile", *(ROOT / "make").glob("*.mk")):
        source = path.read_text()
        for target in re.findall(r"^([a-zA-Z][\w-]*):(?![=])", source, re.M):
            assert f".PHONY: {target}\n{target}:" in source


def test_render_copy_excludes_and_preserves_preexisting_deployment_outputs(tmp_path):
    source = tmp_path / "source"
    scratch = tmp_path / "scratch"
    for directory in ("platform", "services", "portals", "contracts"):
        (source / directory).mkdir(parents=True)
    files = {
        "eks-oss/rendered/irsa/deploy-output.yaml": b"original-eks-oss",
        "aws-managed/rendered/managed-endpoints/config.yaml": b"original-managed",
    }
    for name, content in files.items():
        path = source / "platform/targets" / name
        path.parent.mkdir(parents=True)
        path.write_bytes(content)
    copy_overlay_sources(source, scratch)
    for name, original in files.items():
        copied = scratch / "platform/targets" / name
        assert not copied.exists()
        copied.parent.mkdir(parents=True, exist_ok=True)
        copied.write_bytes(b"generated-for-test")
        assert (source / "platform/targets" / name).read_bytes() == original


@pytest.mark.parametrize("visible_after_create", [False, True])
def test_topic_job_fails_unless_every_topic_exists_after_creation(monkeypatch, visible_after_create):
    script = next(yaml.safe_load_all(
        (ROOT / "platform/foundation/integration/message-broker/04-kafka-init.yaml").read_text()
    ))["data"]["create_topics.py"]
    metadata = SimpleNamespace(error=None, partitions={0})
    expected = "expected-topic"
    requested = []
    package = ModuleType("confluent_kafka")
    admin = ModuleType("confluent_kafka.admin")

    def creation_raced():
        raise RuntimeError("creation raced")

    class AdminClient:
        def __init__(self, config):
            self.config = config

        def list_topics(self, *, timeout):
            return SimpleNamespace(topics={expected: metadata} if requested and visible_after_create else {})

        def create_topics(self, topics, *, request_timeout):
            requested.extend(topics)
            return {expected: SimpleNamespace(result=creation_raced)}

    admin.AdminClient = AdminClient
    admin.NewTopic = lambda name, **_: name
    monkeypatch.setitem(sys.modules, "confluent_kafka", package)
    monkeypatch.setitem(sys.modules, "confluent_kafka.admin", admin)
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "broker:9092")
    monkeypatch.setenv("KAFKA_SECURITY_PROTOCOL", "PLAINTEXT")
    monkeypatch.setenv("TOPIC_TEST_EXPECTED", expected)
    monkeypatch.setenv("TOPIC_REPLICATION_FACTOR", "3")
    monkeypatch.setattr("time.sleep", lambda _: None)
    if visible_after_create:
        exec(script, {})
    else:
        with pytest.raises(SystemExit, match="Missing Kafka topics: expected-topic"):
            exec(script, {})
    assert expected in requested and "3" not in requested


@pytest.mark.parametrize("name", ["02-flink-submit-cdc.yaml", "03-flink-submit-bureau.yaml"])
@pytest.mark.parametrize("manager_ready", [True, False])
def test_flink_submit_fails_on_bad_submission_or_unavailable_manager(tmp_path, name, manager_ready):
    container = yaml.safe_load((ROOT / "services/stream-features/deploy" / name).read_text())["spec"]["template"]["spec"]["containers"][0]
    for command, body in {
        "curl": f"exit {0 if manager_ready else 1}",
        "flink": "exit 44",
        "sleep": "exit 0",
    }.items():
        file = tmp_path / command
        file.write_text(f"#!/bin/sh\n{body}\n")
        file.chmod(0o700)
    result = subprocess.run(["bash", "-c", container["command"][-1]], capture_output=True, text=True,
                            env={"PATH": f"{tmp_path}:{os.defpath}"})
    assert result.returncode == (44 if manager_ready else 1)
    assert "submitted" not in result.stdout


@pytest.mark.parametrize("mode", ["earliest-offset", "latest-offset"])
def test_flink_recovery_sets_explicit_cold_start_and_separates_submit_jobs(mode, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts/test-env"))
    from flink_recover import prepare_manifests

    config = {"kind": "ConfigMap", "metadata": {"name": "flink-config"}, "data": {}}
    names = ("flink-submit-pii", "flink-submit-bureau")
    jobs = [{"kind": "Job", "metadata": {"name": name}} for name in names]
    infra, submit = prepare_manifests(yaml.safe_dump_all([config, *jobs]), mode)
    assert infra[0]["data"]["FLINK_SCAN_STARTUP_MODE"] == mode
    assert [job["metadata"]["name"] for job in submit] == list(names)


@pytest.mark.parametrize("target", ["eks-oss", "aws-managed"])
@pytest.mark.parametrize("env", ["test", "prod"])
def test_secret_make_dry_run_disables_writes_and_selects_the_expected_environment(tmp_path, target, env):
    result = subprocess.check_output(
        ["make", "-n", f"target-{target}-put-secrets", f"ENV={env}", "APPLY=0"],
        cwd=ROOT, env={"PATH": os.defpath, "HOME": str(tmp_path)}, text=True,
    )
    assert "--apply" not in result and "verify-backend" not in result
    assert f"--env {env}" in result
    assert ("AWS_ENDPOINT_URL=" in result and "emulator_credentials" in result) == (env == "test")


def test_prod_backend_checks_identity_before_init_and_enforces_locking(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    aws = bin_dir / "aws"
    aws.write_text('#!/bin/sh\nprintf "%s\\n" "$ACCOUNT"\n')
    terraform = bin_dir / "terraform"
    terraform.write_text(r"""#!/bin/bash
set -eu
stage="${1#-chdir=}"
printf '%s\n' "${*:2}" >> "$TRACE"
grep -q 'use_lockfile *= true' "$stage/backend_override.tf"
grep -q 'allowed_account_ids = \["123456789012"\]' "$stage/backend_override.tf"
test "$AWS_IGNORE_CONFIGURED_ENDPOINT_URLS" = true
""")
    aws.chmod(0o700)
    terraform.chmod(0o700)
    trace = tmp_path / "trace"
    command = ["bash", "scripts/prod-terraform.sh", "aws-managed", "plan"]
    env = {"PATH": f"{bin_dir}:{os.defpath}", "HOME": str(tmp_path), "TRACE": str(trace), "TMPDIR": str(tmp_path),
           "TF_PROD_STATE_BUCKET": "test-state-bucket", "AWS_PROD_ACCOUNT_ID": "123456789012"}
    failed = subprocess.run(command, cwd=ROOT, env={**env, "ACCOUNT": "333333333333"}, capture_output=True, text=True)
    assert failed.returncode == 2 and not trace.exists()
    allowed = subprocess.run(command, cwd=ROOT, env={**env, "ACCOUNT": "123456789012"}, capture_output=True, text=True)
    assert allowed.returncode == 0, allowed.stderr
    run = trace.read_text()
    assert "-backend-config=key=credit-risk/aws-managed/terraform.tfstate" in run
    assert "plan -var-file=prod.tfvars -lock=true" in run
    assert "-var emulator_endpoint=" in run


def test_no_recipe_ends_with_an_open_line_continuation():
    """A moved or edited recipe must not stop in the middle of a multi-line command."""
    for path in (ROOT / "Makefile", *(ROOT / "make").glob("*.mk")):
        lines = path.read_text().split("\n")
        for number, line in enumerate(lines[:-1], 1):
            if line.endswith("\\") and not line.lstrip().startswith("#"):
                assert lines[number].strip(), f"{path.name}:{number} continues into a blank line"


def _prod_terraform(*args, env=None):
    base = {"PATH": os.environ["PATH"]}
    return subprocess.run(["bash", str(ROOT / "scripts/prod-terraform.sh"), *args], env={**base, **(env or {})},
                          capture_output=True, text=True)


def test_prod_terraform_rejects_unknown_target_and_operation():
    assert _prod_terraform("bogus", "plan").returncode == 2
    result = _prod_terraform("eks-oss", "destroy")
    assert result.returncode == 2 and "Expected plan" in result.stderr


def test_prod_terraform_requires_the_expected_account_and_state_bucket():
    missing_account = _prod_terraform("eks-oss", "plan")
    assert missing_account.returncode == 2 and "AWS_PROD_ACCOUNT_ID" in missing_account.stderr
    bad_account = _prod_terraform("eks-oss", "plan", env={"AWS_PROD_ACCOUNT_ID": "123"})
    assert bad_account.returncode == 2 and "AWS_PROD_ACCOUNT_ID" in bad_account.stderr
    missing_bucket = _prod_terraform("aws-managed", "plan", env={"AWS_PROD_ACCOUNT_ID": "123456789012"})
    assert missing_bucket.returncode == 2 and "TF_PROD_STATE_BUCKET" in missing_bucket.stderr


def test_release_digest_check_rejects_placeholders_and_accepts_real_digests(tmp_path):
    script = ROOT / "scripts/check-release-digests.py"
    placeholder = tmp_path / "k.yaml"
    placeholder.write_text("images:\n  - digest: sha256:" + "0" * 64 + "   # set per release\n")
    assert subprocess.run([sys.executable, str(script), str(placeholder)], capture_output=True).returncode == 1
    real = tmp_path / "r.yaml"
    real.write_text("images:\n  - digest: sha256:" + "ab12" * 16 + "\n")
    assert subprocess.run([sys.executable, str(script), str(real)], capture_output=True).returncode == 0
    # the checked-in UAT overlay is a template: it must be rejected until a candidate fills it in
    uat = ROOT / "platform/environments/uat/kustomization.yaml"
    assert subprocess.run([sys.executable, str(script), str(uat)], capture_output=True).returncode == 1


def _provenance_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location("check_render_provenance", ROOT / "scripts/check-render-provenance.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_render_provenance_blocks_an_apply_from_another_target_environment_or_store(tmp_path):
    import json

    check = _provenance_module().check
    assert check(tmp_path, "eks-oss", "test", "minio")[0].endswith("render this target again")  # missing file
    (tmp_path / "provenance.json").write_text(json.dumps(
        {"rendered_for": "aws-managed", "env": "test", "object_store": "s3", "terraform_outputs_sha256": "a" * 64}))
    assert check(tmp_path, "aws-managed", "test", "s3") == []
    problems = check(tmp_path, "eks-oss", "prod", "minio")
    assert len(problems) == 3 and any("rendered_for" in p for p in problems) and any("env" in p for p in problems)


def test_render_provenance_needs_the_outputs_digest_and_the_same_digest_in_both_directories(tmp_path):
    import json

    module = _provenance_module()
    first, second = tmp_path / "aws", tmp_path / "eks"
    for directory, digest in ((first, "a" * 64), (second, "b" * 64)):
        directory.mkdir()
        (directory / "provenance.json").write_text(json.dumps(
            {"rendered_for": "aws-managed", "env": "test", "object_store": "s3", "terraform_outputs_sha256": digest}))
    assert module.check_same_outputs(first, second)  # rendered from different Terraform outputs
    (second / "provenance.json").write_text((first / "provenance.json").read_text())
    assert module.check_same_outputs(first, second) == []
    (first / "provenance.json").write_text(json.dumps({"rendered_for": "aws-managed", "env": "test", "object_store": "s3"}))
    assert any("terraform_outputs_sha256" in p for p in module.check(first, "aws-managed", "test", "s3"))


def test_apply_recipes_check_render_provenance_first():
    # These overlays reference generated inputs through Kustomize.
    indirect_inputs = {
        "apply-aws-managed-overlay": {"$(AWS_MANAGED)/rendered", "$(EKS_OSS)/rendered"},
        "apply-eks-oss-overlay": {"$(EKS_OSS)/rendered"},
        "apply-target-eso": {"$(EKS_OSS)/rendered"},
        "k8s-ops-db-ha-prod": {"platform/targets/eks-oss/rendered"},
    }
    recipes = re.compile(r"^([\w.-]+(?:[ \t]+[\w.-]+)*):(?!=)[^\n]*\n((?:\t[^\n]*\n?)*)", re.M)
    rendered_path = re.compile(r"[^\s\"'=;,|]+/rendered(?=[/\s\"',;|)]|$)")
    apply = re.compile(r"\b(?:kubectl|terraform)\s+apply\b")
    checked_targets = set()
    missing = []
    for path in (ROOT / "Makefile", *sorted((ROOT / "make").glob("*.mk"))):
        for targets, body in recipes.findall(path.read_text().replace("\\\n", " ")):
            commands = "\n".join(line for line in body.splitlines() if not line.lstrip().startswith("#"))
            first_apply = apply.search(commands)
            if first_apply is None:
                continue
            earlier_checks = set(re.findall(
                r"\bcheck-render-provenance\.py\s+[\"']?([^\s\"']+)", commands[:first_apply.start()]
            ))
            for target in targets.split():
                inputs = set(rendered_path.findall(commands)) | indirect_inputs.get(target, set())
                if inputs:
                    checked_targets.add(target)
                for render_dir in sorted(inputs - earlier_checks):
                    missing.append(f"{path.relative_to(ROOT)}:{target} needs a check for {render_dir}")

    assert indirect_inputs.keys() <= checked_targets
    assert not missing, "\n".join(missing)


@pytest.mark.parametrize(("target", "store"), [("eks-oss", "minio"), ("aws-managed", "s3")])
def test_prod_eso_checks_provenance_for_the_rendering_target(target, store):
    args = [f"ESO_RENDER_TARGET={target}"] if target == "aws-managed" else []
    commands = subprocess.check_output(["make", "-n", "apply-target-eso", "ENV=prod", *args], cwd=ROOT, text=True)
    check = f"scripts/check-render-provenance.py platform/targets/eks-oss/rendered --target {target} --env prod --object-store {store}"
    assert commands.index(check) < commands.index("kubectl apply")


def test_both_renderers_stamp_their_output_with_provenance(tmp_path):
    outputs = json.dumps({"region": {"value": "us-east-1"}, "emulator_endpoint": {"value": "https://192.168.49.50:9297"},
                          "cluster_name": {"value": "crs"}, "bucket_names": {"value": {"loan-documents": "loan-documents"}},
                          "kms_aliases": {"value": {"pii-kek": "alias/crs-pii-kek"}}})
    src = tmp_path / "out.json"
    src.write_text(outputs)
    eks_dir = tmp_path / "eks"
    result = subprocess.run([sys.executable, str(ROOT / "infra/terraform/targets/eks-oss/render_outputs.py"), "--env", "test",
                             "--out-dir", str(eks_dir), "--input", str(src)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    stamp = json.loads((eks_dir / "provenance.json").read_text())
    assert stamp["rendered_for"] == "eks-oss" and stamp["object_store"] == "minio" and stamp["env"] == "test"
    assert len(stamp["terraform_outputs_sha256"]) == 64


def test_static_lab_emulator_addresses_match_the_shared_defaults():
    defaults = dict(line.split("=", 1) for line in (ROOT / "scripts/test-env/lab-endpoint.env").read_text().splitlines())
    ip, port = defaults["LAB_EMULATOR_IP"], defaults["LAB_EMULATOR_PORT"]
    tfvars = [ROOT / f"infra/terraform/targets/{target}/test.tfvars" for target in ("eks-oss", "aws-managed")]
    for path in tfvars:
        assert re.findall(r'^emulator_endpoint\s*=\s*"([^"]+)"', path.read_text(), re.M) == [f"https://{ip}:{port}"]

    egress = ROOT / "platform/targets/eks-oss/egress-test"
    for path in egress.glob("*.yaml"):
        for policy in yaml.safe_load_all(path.read_text()):
            if policy["kind"] == "NetworkPolicy":
                for rule in policy["spec"]["egress"]:
                    assert {peer["ipBlock"]["cidr"] for peer in rule["to"]} == {f"{ip}/32"}
                    assert {entry["port"] for entry in rule["ports"]} == {int(port)}

    files = [ROOT / name for name in (
        "Makefile", "make/eks-oss.mk", "infra/emulator/run.sh", "infra/emulator/probes/env.sh",
        "platform/targets/eks-oss/scripts/emulator-prepare.sh",
    )] + tfvars + list((ROOT / "scripts/test-env").glob("*.sh"))
    for path in files:
        source = path.read_text()
        assert set(re.findall(r"https://(\d+(?:\.\d+){3}:\d+)", source)) <= {f"{ip}:{port}"}, path
        assert set(re.findall(r"emulator-home/(\d+)", source)) <= {port}, path
    probes = (ROOT / "infra/emulator/probes/env.sh").read_text()
    assert f"EMU_IP:-{ip}" in probes and f"https://$EMU_IP:{port}" in probes


@pytest.mark.parametrize("target", ["k8s-keda-prod", "k8s-ops-db-ha-prod"])
def test_production_only_stages_refuse_to_run_outside_prod(target):
    result = subprocess.run(["make", target, "ENV=test", "TARGET=eks-oss"], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 2 and "ENV=prod" in result.stderr


def test_local_initdb_states_which_migrations_it_applies():
    """The local initializer is a reduced schema; its header must name the real last migration it includes."""
    text = (ROOT / "scripts/local/initdb/01-operations.sql").read_text()
    applied = sorted(int(m) for m in re.findall(r"^\\i /schemas/(\d{3})_", text, re.M))
    schema = sorted(int(p.name[:3]) for p in (ROOT / "services/loan-api/schema").glob("[0-9][0-9][0-9]_*.sql"))
    header = text.split("\\i", 1)[0]
    if applied != schema:
        assert "Reduced demo schema" in header
        assert f"001 to {applied[-1]:03d}" in header


@pytest.mark.parametrize("path", [
    "portals/apps/applicant-portal/app/apply/actions.ts",
    "portals/apps/staff-portal/app/applications/new/page.tsx",
])
def test_both_application_forms_send_an_idempotency_key_derived_from_the_payload(path):
    text = (ROOT / path).read_text()
    assert re.search(r'"Idempotency-Key": submissionKey\("(customers|staff)", payload\)', text)
    assert "body: payload" in text


def test_check_release_digests_target_runs_the_guard():
    result = subprocess.run(["make", "-n", "check-release-digests"], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0 and "scripts/check-release-digests.py" in result.stdout
