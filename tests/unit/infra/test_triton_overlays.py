"""The final Triton manifests per device and environment, rendered with kustomize."""
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.skipif(shutil.which("kubectl") is None, reason="kubectl not installed")

ROOT = Path(__file__).resolve().parents[3]
BASE = "platform/ml/triton"
OVERLAYS = {
    "gpu": BASE,
    "cpu": f"{BASE}/cpu",
    "lab": f"{BASE}/overlays/lab",
    "lab-cpu": f"{BASE}/overlays/lab-cpu",
}


def _render(path: str) -> dict:
    out = subprocess.run(["kubectl", "kustomize", "--load-restrictor", "LoadRestrictionsNone", str(ROOT / path)],
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    docs = [d for d in yaml.safe_load_all(out.stdout) if d]
    return next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "triton")


@pytest.mark.parametrize("name", OVERLAYS)
def test_device_settings_agree_between_server_and_publisher(name):
    deployment = _render(OVERLAYS[name])
    spec = deployment["spec"]["template"]["spec"]
    server_limits = spec["containers"][0]["resources"]["limits"]
    publisher_env = {e["name"]: e.get("value") for e in spec["initContainers"][0].get("env", [])}
    if name.endswith("cpu") or name == "cpu":
        assert "nvidia.com/gpu" not in server_limits
        assert publisher_env.get("TRITON_DEVICE") == "cpu"
    else:
        assert server_limits.get("nvidia.com/gpu") == 1
        assert publisher_env.get("TRITON_DEVICE", "gpu") == "gpu"


@pytest.mark.parametrize("name", [n for n in OVERLAYS if n.startswith("lab")])
def test_lab_overlays_use_the_lab_memory_request(name):
    spec = _render(OVERLAYS[name])["spec"]["template"]["spec"]
    assert spec["containers"][0]["resources"]["requests"]["memory"] == "768Mi"
