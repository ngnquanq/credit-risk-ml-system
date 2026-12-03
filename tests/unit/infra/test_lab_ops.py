"""Lab operations (make/lab.mk): slim/full script, lab Triton overlays, ingress 429 config, emulator restore script."""

import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
LAB_MK = (ROOT / "make/lab.mk").read_text()
RESTORE = ROOT / "scripts/lab/emulator_restore.sh"
SLIM = ROOT / "scripts/lab/slim.sh"


@pytest.mark.parametrize("script", [RESTORE, SLIM])
def test_scripts_parse(script):
    subprocess.run(["bash", "-n", str(script)], check=True)


@pytest.mark.parametrize(
    "target",
    [
        "lab-slim",
        "lab-full",
        "lab-status",
        "k8s-ingress-config",
        "k8s-triton-lab",
        "lab-emulator-restore",
    ],
)
def test_make_targets_have_help_and_phony(target):
    assert re.search(rf"^{target}: ## \S.+$", LAB_MK, re.MULTILINE)
    assert target in re.search(r"^\.PHONY:(.*)$", LAB_MK, re.MULTILINE).group(1)
    assert not re.search(rf"^{target}:", (ROOT / "Makefile").read_text(), re.MULTILINE)


def test_slim_records_replicas_before_scaling_and_full_restores():
    text = SLIM.read_text()
    assert text.index("patch cm") < text.index('scale_to "$kind" "$ns" "$name" 0')
    assert "lab-slim-state" in text and "delete cm" in text
    for protected in ("api-service", "triton", "flink", "kafka-broker", "ops-postgres"):
        assert f"|{protected}" not in text.split("CANDIDATES=(")[1].split(")")[0]


def _triton_patch(path):
    kust = yaml.safe_load((ROOT / path / "kustomization.yaml").read_text())
    ops = yaml.safe_load(kust["patches"][0]["patch"])
    return {o["path"]: o["value"] for o in ops}


@pytest.mark.parametrize(
    "overlay",
    ["platform/ml/triton/overlays/lab", "platform/ml/triton/overlays/lab-cpu"],
)
def test_lab_triton_overlay_memory_request_matches_make(overlay):
    value = _triton_patch(overlay)[
        "/spec/template/spec/containers/0/resources/requests/memory"
    ]
    assert value == "768Mi"
    assert f"TRITON_LAB_MEMORY_REQUEST := {value}" in LAB_MK


def test_lab_cpu_overlay_builds_on_cpu_and_gpu_overlay_on_base():
    assert yaml.safe_load(
        (ROOT / "platform/ml/triton/overlays/lab-cpu/kustomization.yaml").read_text()
    )["resources"] == ["../../cpu"]
    assert yaml.safe_load(
        (ROOT / "platform/ml/triton/overlays/lab/kustomization.yaml").read_text()
    )["resources"] == ["../../base"]


def test_eks_oss_test_apply_patches_lab_memory():
    main = (ROOT / "Makefile").read_text()
    assert "$(TRITON_LAB_PATCH)" in main and "filter test,$(ENV)" in main


def test_ingress_nginx_status_codes_are_in_the_repo_and_k8s_up():
    cm = yaml.safe_load(
        (ROOT / "platform/foundation/ingress-nginx/configmap.yaml").read_text()
    )
    assert cm["metadata"] == {
        "name": "ingress-nginx-controller",
        "namespace": "ingress-nginx",
    }
    assert cm["data"] == {
        "limit-req-status-code": "429",
        "limit-conn-status-code": "429",
    }
    kust = yaml.safe_load(
        (ROOT / "platform/foundation/ingress-nginx/kustomization.yaml").read_text()
    )
    assert kust["resources"] == ["configmap.yaml"]
    up = re.search(
        r"^k8s-up:.*?(?=^\S)", (ROOT / "Makefile").read_text(), re.MULTILINE | re.DOTALL
    ).group(0)
    assert "platform/foundation/ingress-nginx" in up


def _executable_lines(path):
    return [
        ln
        for ln in path.read_text().splitlines()
        if ln.strip() and not ln.lstrip().startswith("#")
    ]


def test_restore_never_passes_emulator_credentials_or_prints_secrets():
    code = "\n".join(_executable_lines(RESTORE))
    assert "--emulator-credentials" not in code
    assert "put_secrets.py" in code and "--apply" in code
    assert not re.search(
        r"echo[^\n]*(password|secret_access|SECRET_KEY)", code, re.IGNORECASE
    )


def test_restore_refuses_prod_and_other_targets():
    code = RESTORE.read_text()
    assert "require_test_env" in code and "TARGET=eks-oss" in code
    out = subprocess.run(
        ["bash", str(RESTORE), "--dry-run"],
        env={"PATH": "/usr/bin:/bin:/usr/local/bin", "ENV": "prod", "HOME": str(ROOT)},
        capture_output=True,
        text=True,
    )
    assert out.returncode == 2


def test_restore_dry_run_lists_every_step_in_order_and_touches_nothing():
    out = subprocess.run(
        ["bash", str(RESTORE), "--dry-run"],
        capture_output=True,
        text=True,
        check=True,
        env={
            "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "HOME": str(ROOT),
        },
    ).stdout
    order = [
        "module.kms",
        "render_outputs.py",
        "put_secrets.py",
        "emulator-prepare.sh",
        "externalsecret",
        "emulator-ca",
        "health summary",
    ]
    pos = [out.index(token) for token in order]
    assert pos == sorted(pos)
    assert "--emulator-credentials" not in out
    assert "-target=module.secrets" in out
