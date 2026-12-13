"""Target eks-oss (P2): the kustomize overlays build, pin their images, keep keys out of prod and carry IRSA for every AWS caller."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from tools import requires_tool

ROOT = Path(__file__).resolve().parents[3]
TARGET = ROOT / "platform/targets/eks-oss"
TF = ROOT / "infra/terraform/targets/eks-oss"
sys.path.insert(0, str(TF))

import render_outputs  # noqa: E402

pytestmark = requires_tool("kubectl")

SAMPLE = {
    "region": {"value": "us-east-1"},
    "cluster_name": {"value": "crs-eks-oss"},
    "bucket_names": {"value": {"loan-documents": "loan-documents", "feast-registry": "feast-registry", "triton-models": "triton-models"}},
    "kms_aliases": {"value": {"pii-kek": "alias/crs-pii-kek"}},
    "emulator_endpoint": {"value": "https://192.168.49.50:9297"},
    "irsa_role_arns": {"value": {"promoter": "arn:aws:iam::123456789012:role/crs-promoter", "triton": "arn:aws:iam::123456789012:role/crs-triton",
                                 "ops-db": "arn:aws:iam::123456789012:role/crs-ops-db"}},
    "irsa_service_accounts": {"value": {"promoter": "model-serving/promoter", "triton": "model-serving/triton", "ops-db": "data-services/ops-db"}},
    "ecr_repository_urls": {"value": {"promoter": "123456789012.dkr.ecr.us-east-1.amazonaws.com/crs/promoter",
                                      "scoring": "123456789012.dkr.ecr.us-east-1.amazonaws.com/crs/scoring"}},
}


@pytest.fixture(scope="module")
def rendered(overlay_targets):
    return overlay_targets / "eks-oss"


def _render(target: Path, env: str):
    out = target / "rendered"
    for name, text in render_outputs.render(SAMPLE, env).items():
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    if env == "test":
        for stale in ("irsa", "ecr-images"):
            shutil.rmtree(out / stale, ignore_errors=True)


def _build(target: Path, path: str, *extra: str) -> list[dict]:
    out = subprocess.run(["kubectl", "kustomize", *extra, str(target / path)], capture_output=True, text=True)
    assert out.returncode == 0, f"{path}: {out.stderr}"
    return [d for d in yaml.safe_load_all(out.stdout) if d]


SERVICES = ["promoter", "scoring", "monitoring", "feast", "api", "triton"]


def _pod_specs(docs):
    for d in docs:
        spec = d.get("spec") or {}
        if d["kind"] in ("Deployment", "Job"):
            yield d["metadata"]["name"], spec["template"]["spec"]
        elif d["kind"] == "CronJob":
            yield d["metadata"]["name"], spec["jobTemplate"]["spec"]["template"]["spec"]
        elif d["kind"] == "Service" and d["apiVersion"].startswith("serving.knative.dev"):
            yield d["metadata"]["name"], spec["template"]["spec"]


@pytest.mark.parametrize("env", ["test", "prod"])
def test_every_overlay_builds_and_pins_every_image(rendered, env):
    _render(rendered, env)
    for service in SERVICES:
        for name, pod in _pod_specs(_build(rendered, f"{service}/{env}")):
            for container in pod.get("initContainers", []) + pod["containers"]:
                image = container["image"]
                tag = image.rsplit("/", 1)[-1]
                assert ("@sha256:" in image) or (":" in tag and not tag.endswith(":latest")), f"{name}: {image}"
    for path in ["shared-config", f"egress-{env}", "external-secrets-" + env]:
        assert _build(rendered, path)
    assert _build(rendered, "stores-prod") if env == "prod" else True


@pytest.mark.parametrize("env", ["test", "prod"])
def test_monitoring_includes_discord_external_secret(rendered, env):
    _render(rendered, env)
    (secret,) = (d for d in _build(rendered, f"monitoring/{env}")
                 if d["kind"] == "ExternalSecret" and d["metadata"]["name"] == "drift-discord")
    assert secret["metadata"]["namespace"] == "monitoring"


def test_eks_oss_keeps_every_object_store_key_at_in_cluster_minio(rendered):
    """Target eks-oss is self-managed: no namespace's shared-endpoints names the emulator or S3 for object storage."""
    for env in ("test", "prod"):
        _render(rendered, env)
        maps = [d for d in _build(rendered, "shared-config") if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "shared-endpoints"]
        assert len(maps) >= 6
        for cm in maps:
            assert cm["data"]["SERVING_MINIO_URL"] == "http://serving-minio.model-serving.svc.cluster.local:9000"
            assert cm["data"]["DATA_MINIO_ENDPOINT"].startswith("data-minio-server.")
            assert cm["data"]["MODEL_REGISTRY_MINIO_URL"].startswith("http://minio.model-registry")
            assert cm["data"]["TRAINING_MINIO_URL"].startswith("http://training-minio.training-data")
            assert cm["data"]["KAFKA_BOOTSTRAP_SERVERS"].startswith("kafka-broker")  # the rest stays


def test_eks_oss_overlays_reference_no_emulator_or_s3_endpoint_for_object_storage(rendered):
    for env in ("test", "prod"):
        _render(rendered, env)
        for service in SERVICES:
            text = yaml.safe_dump(_build(rendered, f"{service}/{env}"))
            # The emulator stays for KMS and Secrets Manager (an AWS_ENDPOINT_URL value is allowed); no object-store key may name it.
            for forbidden in ("s3.us-east-1.amazonaws.com", "s3.amazonaws.com"):
                assert forbidden not in text, f"{service}/{env}: {forbidden}"
            for doc in _build(rendered, f"{service}/{env}"):
                if doc["kind"] == "ConfigMap" and doc["metadata"]["name"] == "shared-endpoints":
                    assert "192.168.49.50" not in yaml.safe_dump(doc["data"])
        text = yaml.safe_dump(_build(rendered, "shared-config"))
        assert "192.168.49.50" not in text and "s3.us-east-1.amazonaws.com" not in text


def test_aws_managed_rendering_points_the_same_overlays_at_s3(rendered):
    """Object storage is the only thing the target switch changes: the aws-managed render of these components names S3."""
    files = render_outputs.render(SAMPLE, "test", object_store="s3")
    assert "https://192.168.49.50:9297" in files["shared-endpoints/kustomization.yaml"]
    assert "APP_MINIO_PUBLIC_URL" in files["api-config/kustomization.yaml"]
    prod = render_outputs.render({**SAMPLE, "emulator_endpoint": {"value": ""}}, "prod", object_store="s3")
    assert "https://s3.us-east-1.amazonaws.com" in prod["shared-endpoints/kustomization.yaml"]
    minio = render_outputs.render(SAMPLE, "test")
    assert "9297" not in minio["shared-endpoints/kustomization.yaml"] and "BUCKET_" not in minio["target-config.env"]
    assert "AWS_ENDPOINT_URL" in minio["api-config/kustomization.yaml"]  # KMS and Secrets Manager stay on the emulator in test


def test_s3_users_trust_the_emulator_ca_in_test_only(rendered):
    _render(rendered, "test")
    for service in ("promoter", "monitoring", "feast", "api", "scoring"):
        pods = dict(_pod_specs(_build(rendered, f"{service}/test")))
        for name, pod in pods.items():
            if name in ("feast-redis",):
                continue
            envs = {e["name"]: e.get("value") for c in pod["containers"] for e in c.get("env", [])}
            assert envs.get("AWS_CA_BUNDLE") == "/etc/emulator-ca/ca.crt", f"{service}/{name}"
    _render(rendered, "prod")
    for service in SERVICES:
        text = json.dumps(_build(rendered, f"{service}/prod"))
        assert "emulator" not in text and "AWS_CA_BUNDLE" not in text, service


def test_s3_clients_are_path_style_and_signed_with_v4_by_the_shared_builder():
    sys.path.insert(0, str(ROOT / "libs"))
    from awsconfig import s3_config

    config = s3_config()
    assert config.signature_version == "s3v4" and config.s3["addressing_style"] == "path"


def test_api_uses_kms_for_personal_data_and_keeps_documents_in_minio(rendered):
    _render(rendered, "test")
    docs = _build(rendered, "api/test")
    config = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "api-config")["data"]
    assert config["APP_PII_KEY_PROVIDER"] == "kms"
    assert config["APP_PII_KMS_KEYS"] == "kms1:alias/crs-pii-kek"
    assert config["APP_MINIO_SECURE"] != "true" and "APP_MINIO_PUBLIC_URL" not in config or not config["APP_MINIO_PUBLIC_URL"].startswith("https://192.168.49.50")


def test_prod_pods_carry_no_static_aws_keys(rendered):
    _render(rendered, "prod")
    for service in SERVICES:
        docs = _build(rendered, f"{service}/prod")
        for name, pod in _pod_specs(docs):
            for container in pod["containers"]:
                for var in container.get("env", []):
                    assert var["name"] not in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "SCORING_BUNDLE_ACCESS_KEY_ID",
                                               "SCORING_BUNDLE_SECRET_ACCESS_KEY"), f"{service}/{name}: {var['name']}"
    mappings = _build(rendered, "secret-mappings-prod")
    keys = {d["metadata"]["name"]: {x["secretKey"] for x in d["spec"]["data"]} for d in mappings}
    assert "minio-root-credentials" not in keys and "triton-models-reader" not in keys
    assert not {"MINIO_ACCESS_KEY", "MINIO_SECRET_KEY"} & keys["api-secrets"]


def test_prod_service_accounts_that_call_aws_are_annotated(rendered):
    _render(rendered, "prod")
    annotated = {}
    for service in ("promoter", "triton"):
        for d in _build(rendered, f"{service}/prod"):
            if d["kind"] == "ServiceAccount":
                annotated[d["metadata"]["name"]] = d["metadata"].get("annotations", {}).get("eks.amazonaws.com/role-arn")
    assert annotated["promoter"].endswith("role/crs-promoter") and annotated["triton"].endswith("role/crs-triton")
    cluster = next(d for d in _build(rendered, "cnpg", "--load-restrictor", "LoadRestrictionsNone") if d["kind"] == "Cluster")
    assert cluster["spec"]["serviceAccountTemplate"]["metadata"]["annotations"]["eks.amazonaws.com/role-arn"].endswith("crs-ops-db")


def test_every_service_account_of_the_terraform_iam_module_exists_in_the_repo_or_is_third_party():
    """IRSA roles are made per ServiceAccount; the first-party ones must exist as manifests."""
    text = (ROOT / "infra/terraform/modules/iam/main.tf").read_text()
    first_party = {"api-service": "api-gateway", "promoter": "model-serving", "triton": "model-serving", "scoring": "kserve",
                   "monitoring": "kserve", "feast-apply": "feature-registry", "feast-stream": "feature-registry", "flink": "data-services"}
    manifests = ""
    for path in list((ROOT / "services").rglob("serviceaccount*.yaml")) + [ROOT / "platform/ml/triton/base/serviceaccount.yaml"]:
        manifests += path.read_text()
    for sa, namespace in first_party.items():
        assert f'sa = "{sa}"' in text and f'namespace = "{namespace}"' in text
        assert f"name: {sa}\n" in manifests, sa


def test_scoring_prod_patch_removes_exactly_the_key_pair_entries():
    base = yaml.safe_load((ROOT / "services/scoring/deploy/scoring-service.yaml").read_text())
    env = list(base["spec"]["template"]["spec"]["containers"][0]["env"])
    overlay = yaml.safe_load((TARGET / "scoring/prod-base/kustomization.yaml").read_text())
    operations = yaml.safe_load(overlay["patches"][0]["patch"])
    removed = [env.pop(int(op["path"].rsplit("/", 1)[1]))["name"] for op in operations if op["op"] == "remove"]
    assert removed == ["AWS_SECRET_ACCESS_KEY", "AWS_ACCESS_KEY_ID", "SCORING_BUNDLE_SECRET_ACCESS_KEY", "SCORING_BUNDLE_ACCESS_KEY_ID"]
    # Prod fails closed on an unsigned credit policy.
    assert [op["value"] for op in operations if op["op"] == "add"] == [{"name": "SCORING_ENVIRONMENT", "value": "prod"}]


def test_flink_target_repeats_the_base_properties_and_sets_group_offsets(rendered):
    _render(rendered, "prod")
    docs = _build(rendered, "flink")
    config = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "flink-config")
    assert config["data"]["FLINK_SCAN_STARTUP_MODE"] == "group-offsets"
    base = (ROOT / "services/stream-features/deploy/01-flink.yaml").read_text()
    for name, pod in _pod_specs(docs):
        if name not in ("flink-jobmanager", "flink-taskmanager"):
            continue
        props = next(e["value"] for e in pod["containers"][0]["env"] if e["name"] == "FLINK_PROPERTIES")
        assert "state.checkpoints.dir: s3://flink-state/checkpoints" in props and "execution.checkpointing.interval" in props
        # eks-oss keeps Flink state on the in-cluster MinIO (2026-12-03), never on AWS S3.
        assert "s3.endpoint: http://flink-state-minio." in props
        for line in props.splitlines():
            if line.startswith(("jobmanager.rpc", "blob.", "akka.", "python.", "taskmanager.")):
                assert line.strip() in base, line


def test_redis_persists_to_a_pvc(rendered):
    _render(rendered, "test")
    docs = _build(rendered, "feast/test")
    assert any(d["kind"] == "PersistentVolumeClaim" and d["metadata"]["name"] == "feast-redis-data" for d in docs)
    redis = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "feast-redis")
    command = redis["spec"]["template"]["spec"]["containers"][0]["command"]
    assert command[command.index("--appendonly") + 1] == "yes" and "--dir" in command
    assert redis["spec"]["strategy"]["type"] == "Recreate"


def test_triton_test_overlay_trusts_the_extra_ca(rendered):
    _render(rendered, "test")
    deployment = next(d for d in _build(rendered, "triton/test") if d["kind"] == "Deployment")
    pod = deployment["spec"]["template"]["spec"]
    assert [c["name"] for c in pod["initContainers"]] == ["publish-models", "extra-ca"]
    publish = pod["initContainers"][0]
    assert publish["command"][:5] == ["python", "-m", "promoter.main", "--once", "--publish-only"]
    env = {e["name"]: e for e in publish["env"]}
    assert env["AWS_CA_BUNDLE"]["value"].startswith("/etc/emulator-ca/")
    assert env["AWS_ACCESS_KEY_ID"]["valueFrom"]["secretKeyRef"]["name"] == "promoter-storage-writer"  # the promoter's Secret, not a copy


def test_triton_liveness_follows_the_repository_not_only_the_process(rendered):
    _render(rendered, "test")
    deployment = next(d for d in _build(rendered, "triton/test") if d["kind"] == "Deployment")
    probe = deployment["spec"]["template"]["spec"]["containers"][0]["livenessProbe"]
    assert probe["exec"]["command"][-1].endswith("/v2/repository/index") and "POST" in probe["exec"]["command"]


def test_triton_prod_init_container_has_no_static_keys(rendered):
    _render(rendered, "prod")
    deployment = next(d for d in _build(rendered, "triton/prod") if d["kind"] == "Deployment")
    publish = deployment["spec"]["template"]["spec"]["initContainers"][0]
    assert publish["name"] == "publish-models"
    assert not {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"} & {e["name"] for e in publish["env"]}


@pytest.mark.parametrize("env", ["test", "prod"])
def test_egress_policies_select_only_pods_that_already_have_one(rendered, env):
    """A NetworkPolicy that selects a pod with no egress policy cuts its DNS: only promoter, triton and scoring may be selected."""
    policies = [d for d in _build(rendered, f"egress-{env}") if d["kind"] == "NetworkPolicy"]
    assert {p["metadata"]["namespace"] for p in policies} == {"model-serving", "kserve"}
    for policy in policies:
        assert policy["spec"]["podSelector"], "an empty selector would take every pod of the namespace"


def test_triton_recreates_its_pod_because_the_gpu_is_single(rendered):
    _render(rendered, "test")
    deployment = next(d for d in _build(rendered, "triton/test") if d["kind"] == "Deployment")
    assert deployment["spec"]["strategy"] == {"type": "Recreate"}
