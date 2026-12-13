"""`make k8s-up` reproduces the lab cluster; `make k8s-audit` and the API manifest wire the audit trail (E13)."""

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


def _make_n(target: str, *args: str) -> str:
    return subprocess.run(["make", "-n", target, *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout


def test_k8s_up_passes_the_lab_flags_by_default():
    out = _make_n("k8s-up")
    for flag in ("--gpus=all", "--cni=calico", "--network=mlops", "--container-runtime=docker", "--kubernetes-version=v1.32.0"):
        assert flag in out


def test_k8s_up_enables_the_lab_addons_and_not_metallb():
    out = _make_n("k8s-up")
    for addon in ("ingress", "metrics-server", "storage-provisioner", "default-storageclass", "nvidia-device-plugin"):
        assert f"addons enable {addon}" in out
    assert "metallb" not in out


def test_k8s_up_without_gpus_drops_the_gpu_flag_and_plugin():
    out = _make_n("k8s-up", "MINIKUBE_GPUS=")
    assert "--gpus" not in out and "nvidia-device-plugin" not in out


def test_k8s_up_warns_that_a_version_change_resets_the_cluster():
    assert "resets the cluster" in _make_n("k8s-up")


def test_k8s_core_establishes_monitor_crds_before_applying_workloads():
    commands = _make_n("k8s-core").replace("\\\n", " ").splitlines()
    apply = next(command for command in commands if command.startswith("kubectl apply --server-side")
                 and "crd-servicemonitors.yaml" in command)
    wait = next(command for command in commands if command.startswith("kubectl wait --for=condition=Established")
                and "crd/servicemonitors.monitoring.coreos.com" in command)
    assert "crd-podmonitors.yaml" in apply
    assert "crd/podmonitors.monitoring.coreos.com" in wait
    for workload in ("api", "decision-recorder"):
        deploy = f"kubectl apply -k services/loan-api/deploy/{workload}/"
        assert commands.index(apply) < commands.index(wait) < commands.index(deploy)


def _api_env():
    deployment = next(d for d in yaml.safe_load_all((ROOT / "services/loan-api/deploy/api/05-api.yaml").read_text()) if d and d["kind"] == "Deployment")
    return {e["name"]: e for e in deployment["spec"]["template"]["spec"]["containers"][0]["env"]}


def test_api_reads_audit_urls_from_an_optional_secret():
    env = _api_env()
    for name, key in (("APP_AUDIT_DATABASE_URL", "writer-url"), ("APP_AUDIT_READER_DATABASE_URL", "reader-url")):
        ref = env[name]["valueFrom"]["secretKeyRef"]
        assert ref == {"name": "audit-secrets", "key": key, "optional": True}


def test_verifier_cronjob_reads_the_same_secret():
    docs = yaml.safe_load_all((ROOT / "services/loan-api/deploy/decision-recorder/09-decision-recorder.yaml").read_text())
    cron = next(d for d in docs if d and d["kind"] == "CronJob")
    env = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["env"][0]
    assert env["valueFrom"]["secretKeyRef"] == {"name": "audit-secrets", "key": "verifier-dsn"}


def test_audit_make_target_creates_database_roles_and_secret_without_printing_passwords():
    out = _make_n("k8s-audit", "-f", "make/audit.mk")
    assert "CREATE DATABASE audit" in out and "services/loan-api/schema/audit/*.sql" in out
    assert out.count("--from-literal=") == 3
    for key in ("writer-url", "reader-url", "verifier-dsn"):
        assert f"--from-literal={key}=" in out
    assert "rollout restart deployment/api-service deployment/decision-recorder" in out
    for deployment in ("api-service", "decision-recorder"):
        assert f"rollout status deployment/{deployment}" in out
    mk = (ROOT / "make/audit.mk").read_text()
    assert not re.search(r"echo[^\n]*\$\$[wrv]\b", mk)


@pytest.mark.parametrize(("target", "source", "existing", "writes"), [
    ("k8s-audit", "env", False, True),
    ("k8s-audit", "env", True, False),
    ("k8s-audit-rotate", "env", True, True),
    ("k8s-audit", "eso", False, False),
])
def test_audit_provision_and_rotation_roll_both_services_after_credentials(tmp_path, target, source, existing, writes):
    kubectl = tmp_path / "kubectl"
    kubectl.write_text("""#!/bin/sh
case "$1" in
  get)
    if [ "$AUDIT_TEST_EXISTING" = yes ]; then printf '%s\n' secret/audit-secrets; fi
    ;;
  exec)
    payload=$(cat)
    case "$payload" in *"ALTER ROLE audit_writer PASSWORD"*) echo passwords >> "$AUDIT_TEST_TRACE";; esac
    ;;
  create) printf '%s\n' fake-secret-manifest ;;
  apply) cat >/dev/null; echo secret >> "$AUDIT_TEST_TRACE" ;;
  rollout) echo "$*" >> "$AUDIT_TEST_TRACE" ;;
  *) exit 99 ;;
esac
""")
    openssl = tmp_path / "openssl"
    openssl.write_text("#!/bin/sh\nprintf '%048d\\n' 123456\n")
    for stub in (kubectl, openssl):
        stub.chmod(0o755)
    trace = tmp_path / "trace"
    result = subprocess.run(
        ["make", "-f", "make/audit.mk", target, f"AUDIT_SECRETS_SOURCE={source}"], cwd=ROOT,
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "AUDIT_TEST_TRACE": str(trace),
             "AUDIT_TEST_EXISTING": "yes" if existing else "no"},
        text=True, capture_output=True, check=True,
    )
    assert "123456" not in result.stdout + result.stderr
    expected = ["passwords", "secret"] if writes else []
    assert trace.read_text().splitlines() == expected + [
        "rollout restart deployment/api-service deployment/decision-recorder -n api-gateway",
        "rollout status deployment/api-service -n api-gateway --timeout=300s",
        "rollout status deployment/decision-recorder -n api-gateway --timeout=300s",
    ]


def test_every_audit_role_has_a_login_and_only_the_writer_can_insert():
    sql = "".join(p.read_text() for p in sorted((ROOT / "services/loan-api/schema/audit").glob("*.sql")))
    for role in ("audit_writer", "audit_reader", "audit_verifier"):
        assert f"CREATE ROLE {role} LOGIN" in sql
    assert re.findall(r"GRANT INSERT[^;]*TO (\w+)", sql) == ["audit_writer"]
    assert not re.search(r"GRANT[^;]*(UPDATE|DELETE|TRUNCATE)", sql)
