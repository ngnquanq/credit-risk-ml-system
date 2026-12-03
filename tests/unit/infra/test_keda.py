"""KEDA ScaledObjects for the Kafka consumers (ADR-0029): rendered manifests agree with the Deployments they scale."""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
KEDA = ROOT / "platform/foundation/keda"
PARTITIONS = 8  # services/stream-features/bootstrap/create_topics.py default

pytestmark = pytest.mark.skipif(shutil.which("kubectl") is None, reason="kubectl not installed")


@pytest.fixture(scope="module")
def scaled():
    out = subprocess.run(["kubectl", "kustomize", str(KEDA / "scaledobjects")], check=True, capture_output=True, text=True).stdout
    docs = [d for d in yaml.safe_load_all(out) if d]
    return {d["metadata"]["name"]: d for d in docs if d["kind"] == "ScaledObject"}


def _deployment(path: Path, name: str) -> dict:
    return next(d for d in yaml.safe_load_all(path.read_text()) if d and d["kind"] == "Deployment" and d["metadata"]["name"] == name)


def _env(deploy: dict) -> dict:
    return {e["name"]: e.get("value") for e in deploy["spec"]["template"]["spec"]["containers"][0]["env"]}


CASES = {
    "bureau-consumer": ("services/loan-api/deploy/consumers/01-query-services.yaml", "data-services"),
    "feature-consumer": ("services/loan-api/deploy/consumers/01-query-services.yaml", "data-services"),
    "decision-recorder": ("services/loan-api/deploy/decision-recorder/09-decision-recorder.yaml", "api-gateway"),
}


def test_one_scaled_object_per_consumer(scaled):
    assert set(scaled) == set(CASES)


@pytest.mark.parametrize("name", sorted(CASES))
def test_scaled_object_targets_the_deployment_and_its_container(scaled, name):
    path, namespace = CASES[name]
    deploy = _deployment(ROOT / path, name)
    obj = scaled[name]
    assert obj["metadata"]["namespace"] == namespace == deploy["metadata"]["namespace"]
    assert obj["spec"]["scaleTargetRef"]["name"] == name
    assert obj["spec"]["envSourceContainerName"] == deploy["spec"]["template"]["spec"]["containers"][0]["name"]
    env = _env(deploy)
    for trigger in obj["spec"]["triggers"]:
        meta = trigger["metadata"]
        assert trigger["type"] == "kafka"
        for key in (k for k in meta if k.endswith("FromEnv")):
            assert meta[key] in env, f"{name}: {meta[key]} is not an env var of the container"


def test_group_ids_are_the_ones_the_consumers_run_with(scaled):
    group = {"bureau-consumer": "bureau-consumer-group", "feature-consumer": "feature-consumer-group", "decision-recorder": "decision-recorder"}
    for name, expected in group.items():
        path, _ = CASES[name]
        assert _env(_deployment(ROOT / path, name))["CONSUMER_GROUP_ID"] == expected


def test_recorder_watches_the_three_topics_it_reads(scaled):
    topics = [t["metadata"]["topic"] for t in scaled["decision-recorder"]["spec"]["triggers"]]
    registry = dict(line.split("=", 1) for line in (ROOT / "contracts/topics/topics.env").read_text().splitlines() if line.startswith("TOPIC_"))
    assert topics == [registry["TOPIC_SCORING"], registry["TOPIC_FEATURE_TIMEOUT"], registry["TOPIC_SCORING_DLQ"]]


@pytest.mark.parametrize("name", sorted(CASES))
def test_bounds_and_damping(scaled, name):
    spec = scaled[name]["spec"]
    assert 2 <= spec["minReplicaCount"] <= spec["maxReplicaCount"] <= PARTITIONS
    assert spec["cooldownPeriod"] >= 300
    behavior = spec["advanced"]["horizontalPodAutoscalerConfig"]["behavior"]
    assert behavior["scaleDown"]["stabilizationWindowSeconds"] >= 300
    assert behavior["scaleDown"]["policies"][0] == {"type": "Pods", "value": 1, "periodSeconds": 300}
    assert all(int(t["metadata"]["lagThreshold"]) > 0 for t in spec["triggers"])


def test_api_service_keeps_its_cpu_hpa(scaled):
    assert "api-service" not in scaled
    text = "\n".join(p.read_text() for p in (ROOT / "services/loan-api/deploy/api").glob("*.yaml"))
    assert "HorizontalPodAutoscaler" in text


def test_the_hpas_the_make_target_deletes_exist_and_are_the_consumer_ones():
    names = []
    for path in (ROOT / "services/loan-api/deploy/consumers").glob("0*-hpa.yaml"):
        names += [d["metadata"]["name"] for d in yaml.safe_load_all(path.read_text()) if d and d["kind"] == "HorizontalPodAutoscaler"]
    make = (ROOT / "make/keda.mk").read_text()
    delete_line = next(row for row in make.splitlines() if "delete hpa" in row)
    assert sorted(names) == sorted(delete_line.split("delete hpa")[1].split("--")[0].split())


def test_chart_version_is_pinned_and_values_exist():
    make = (ROOT / "make/keda.mk").read_text()
    assert "KEDA_CHART_VERSION ?= 2." in make and "--version $(KEDA_CHART_VERSION)" in make
    assert yaml.safe_load((KEDA / "values.yaml").read_text())["resources"]["operator"]["limits"]["memory"]
