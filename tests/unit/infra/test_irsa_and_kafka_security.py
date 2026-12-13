"""AWS targets: pods reach AWS through IRSA (no static keys in prod) and the in-cluster Kafka of eks-oss prod takes TLS + SCRAM only.

The lab (test, AWS Emulator) keeps static keys and plaintext Kafka on purpose; these tests pin that difference.
"""

import importlib.util
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
TF = ROOT / "infra/terraform/targets/eks-oss"
sys.path.insert(0, str(TF))

import render_outputs  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("kubectl") is None, reason="kubectl not installed")

ACCOUNT = "123456789012"
# role key -> namespace/serviceaccount: the first-party roles of infra/terraform/modules/iam
ROLES = {
    "api-service": "api-gateway/api-service", "promoter": "model-serving/promoter", "triton": "model-serving/triton",
    "scoring": "kserve/scoring", "monitoring": "kserve/monitoring", "feast-apply": "feature-registry/feast-apply",
    "feast-stream": "feature-registry/feast-stream", "flink": "data-services/flink", "external-secrets": "external-secrets/external-secrets",
}
SAMPLE = {
    "region": {"value": "us-east-1"}, "cluster_name": {"value": "crs-eks-oss"},
    "bucket_names": {"value": {"loan-documents": "loan-documents"}}, "kms_aliases": {"value": {"pii-kek": "alias/crs-pii-kek"}},
    "emulator_endpoint": {"value": "https://192.168.49.50:9297"},
    "irsa_role_arns": {"value": {k: f"arn:aws:iam::{ACCOUNT}:role/crs-{k}" for k in ROLES}},
    "irsa_service_accounts": {"value": ROLES},
}


def _write(files: dict[str, str], target: Path):
    for name, text in files.items():
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        (target / name).write_text(text)


@pytest.fixture
def prod_rendered(overlay_targets):
    eks = overlay_targets / "eks-oss"
    _write(render_outputs.render(SAMPLE, "prod"), eks / "rendered")
    return eks


@pytest.fixture
def aws_rendered(overlay_targets):
    managed = overlay_targets / "aws-managed"
    spec = importlib.util.spec_from_file_location("aws_managed_render_outputs_irsa", ROOT / "infra/terraform/targets/aws-managed/render_outputs.py")
    aws = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(aws)
    sample = {**SAMPLE, "rds_address": {"value": "ops.abc.us-east-1.rds.amazonaws.com"}, "redis_primary_endpoint": {"value": "master.feast.abc.cache.amazonaws.com"},
              "msk_bootstrap_brokers_sasl_scram": {"value": "b-1.crs.abc.c2.kafka.us-east-1.amazonaws.com:9096"}}
    aws.write(aws.render(sample, "prod"), managed / "rendered", ())
    aws.write(aws.eks_oss.render(sample, "prod", object_store="s3"), overlay_targets / "eks-oss/rendered", ())
    return managed


def _build(path: Path, *extra: str) -> list[dict]:
    out = subprocess.run(["kubectl", "kustomize", "--load-restrictor", "LoadRestrictionsNone", *extra, str(path)], capture_output=True, text=True)
    assert out.returncode == 0, f"{path}: {out.stderr}"
    return [d for d in yaml.safe_load_all(out.stdout) if d]


def _annotated(docs: list[dict]) -> dict[str, str]:
    return {
        d["metadata"]["name"]: d["metadata"]["annotations"]["eks.amazonaws.com/role-arn"]
        for d in docs
        if d["kind"] == "ServiceAccount" and "eks.amazonaws.com/role-arn" in (d["metadata"].get("annotations") or {})
    }


EKS_OSS_NO_AWS_CALLER = {"flink"}


def test_every_first_party_iam_role_is_attached_to_its_service_account_in_the_prod_overlays(prod_rendered):
    found: dict[str, str] = {}
    for overlay in ("api/prod", "scoring/prod", "monitoring/prod", "feast/prod", "promoter/prod", "triton/prod", "flink"):
        found.update(_annotated(_build(prod_rendered / overlay)))
    found.update(_annotated(_build(prod_rendered / "external-secrets-prod")))
    for key, ns_sa in ROLES.items():
        sa = ns_sa.split("/")[1]
        if key in EKS_OSS_NO_AWS_CALLER:
            # eks-oss keeps object storage on MinIO (ADR-0020 amendment, 2026-12-03): Flink checkpoints there and makes
            # no AWS call, so it carries no IRSA role; aws-managed Flink keeps its role (next test).
            assert sa not in found, f"ServiceAccount {sa} should have no IRSA annotation on eks-oss"
            continue
        assert found.get(sa, "").endswith(f"role/crs-{key}"), f"ServiceAccount {sa} has no IRSA annotation for role {key}"


def test_aws_managed_prod_overlays_inherit_the_irsa_annotations(aws_rendered):
    found: dict[str, str] = {}
    for overlay in ("api/prod", "flink/prod", "feast/prod", "monitoring/prod", "scoring/prod"):
        found.update(_annotated(_build(aws_rendered / overlay)))
    assert {"api-service", "flink"} <= set(found), found


def test_prod_carries_no_static_aws_keys_and_eso_uses_web_identity(prod_rendered):
    store = next(d for d in _build(prod_rendered / "stores-prod") if d["kind"] == "ClusterSecretStore")
    auth = store["spec"]["provider"]["aws"]["auth"]
    assert "jwt" in auth and "secretRef" not in auth
    for overlay in ("api/prod", "scoring/prod", "feast/prod", "promoter/prod", "triton/prod"):
        text = yaml.safe_dump(_build(prod_rendered / overlay))
        assert "AWS_SECRET_ACCESS_KEY" not in text and "aws-credentials" not in text, overlay


def test_the_lab_store_keeps_static_keys_and_says_so():
    path = ROOT / "platform/foundation/external-secrets/stores/cluster-secret-store.yaml"
    text = path.read_text()
    assert "secretRef" in text and "static key pair" in text and "IRSA" in text


def test_iam_trust_is_bound_to_one_service_account_and_audience():
    text = (ROOT / "infra/terraform/modules/iam/main.tf").read_text()
    assert "sts:AssumeRoleWithWebIdentity" in text and ':sub"' in text and ':aud"' in text and "sts.amazonaws.com" in text
    assert "kms:Decrypt" in text and '"*"' not in re.sub(r"#.*", "", text).replace('"Null"', "")


def test_terraform_targets_validate():
    if shutil.which("terraform") is None:
        pytest.skip("terraform not installed")
    for target in ("eks-oss", "aws-managed"):
        path = ROOT / "infra/terraform/targets" / target
        if not (path / ".terraform").exists():
            pytest.skip("terraform init has not been run")
        out = subprocess.run(["terraform", "validate", "-no-color"], cwd=path, capture_output=True, text=True)
        assert out.returncode == 0, out.stdout + out.stderr


# ---- Kafka on the eks-oss prod target: TLS + SASL/SCRAM --------------------------------------------------------------

def _env(container: dict) -> dict[str, str]:
    return {e["name"]: e.get("value", "<secret>") for e in container.get("env", [])}


@pytest.fixture(scope="module")
def secure_messaging(overlay_targets):
    return _build(overlay_targets / "eks-oss" / "messaging/prod")


def test_broker_listens_only_with_sasl_ssl_for_clients(secure_messaging):
    sts = next(d for d in secure_messaging if d["kind"] == "StatefulSet")
    kafka = next(c for c in sts["spec"]["template"]["spec"]["containers"] if c["name"] == "kafka")
    env = _env(kafka)
    protocols = dict(p.split(":") for p in env["KAFKA_LISTENER_SECURITY_PROTOCOL_MAP"].split(","))
    assert protocols["CLIENT"] == "SASL_SSL" and "PLAINTEXT" not in protocols
    listeners = dict(item.split("://") for item in env["KAFKA_LISTENERS"].split(","))
    assert listeners["CLIENT"] == "0.0.0.0:9092"
    # the plaintext listeners are loopback only and never advertised to clients
    assert listeners["LOCAL"].startswith("127.0.0.1:") and listeners["CONTROLLER"].startswith("127.0.0.1:")
    advertised = dict(item.split("://") for item in env["KAFKA_ADVERTISED_LISTENERS"].split(","))
    assert advertised["CLIENT"].startswith("kafka-broker.data-services.svc") and advertised["LOCAL"].startswith("127.0.0.1:")
    assert env["KAFKA_INTER_BROKER_LISTENER_NAME"] == "LOCAL"
    assert env["KAFKA_SASL_ENABLED_MECHANISMS"] == "SCRAM-SHA-512"
    assert env["KAFKA_LISTENER_NAME_CLIENT_SSL_KEYSTORE_TYPE"] == "PEM"
    assert env["KAFKA_LISTENER_NAME_CLIENT_SCRAM__SHA__512_SASL_JAAS_CONFIG"].startswith("org.apache.kafka.common.security.scram.ScramLoginModule")
    assert not any("PASSWORD" in k and "value" in str(v) and v != "<secret>" for k, v in env.items())


def test_broker_certificate_comes_from_the_internal_ca_and_names_the_service(secure_messaging):
    cert = next(d for d in secure_messaging if d["kind"] == "Certificate")
    assert cert["spec"]["issuerRef"]["name"] == "crs-internal-ca" and cert["spec"]["privateKey"]["encoding"] == "PKCS8"
    assert "kafka-broker.data-services.svc.cluster.local" in cert["spec"]["dnsNames"]
    sts = next(d for d in secure_messaging if d["kind"] == "StatefulSet")
    pod = sts["spec"]["template"]["spec"]
    assert any(v.get("secret", {}).get("secretName") == "kafka-broker-tls" for v in pod["volumes"])
    assert pod["initContainers"][0]["name"] == "kafka-keystore"


def test_scram_user_sidecar_reads_credentials_from_the_secret_only(secure_messaging):
    sts = next(d for d in secure_messaging if d["kind"] == "StatefulSet")
    sidecar = next(c for c in sts["spec"]["template"]["spec"]["containers"] if c["name"] == "scram-users")
    refs = {e["name"]: e["valueFrom"]["secretKeyRef"]["name"] for e in sidecar["env"] if "valueFrom" in e}
    assert refs == {"KAFKA_SASL_USERNAME": "kafka-client-credentials", "KAFKA_SASL_PASSWORD": "kafka-client-credentials"}
    assert "127.0.0.1:9094" in sidecar["args"][0]
    es = [d for d in secure_messaging if d["kind"] == "ExternalSecret" and d["metadata"]["name"] == "kafka-client-credentials"]
    assert es and es[0]["metadata"]["namespace"] == "data-services"


@pytest.mark.parametrize("name", ["schema-registry", "kafka-ui"])
def test_broker_clients_in_the_namespace_speak_sasl_ssl(secure_messaging, name):
    deployment = next(d for d in secure_messaging if d["kind"] == "Deployment" and d["metadata"]["name"] == name)
    env = _env(deployment["spec"]["template"]["spec"]["containers"][0])
    text = " ".join(f"{k}={v}" for k, v in env.items())
    assert "SASL_SSL" in text and "SCRAM-SHA-512" in text and "/etc/kafka-ca/ca.crt" in text
    names = list(env)
    jaas = next(k for k in names if k.endswith("SASL_JAAS_CONFIG"))
    # $(VAR) expansion only sees variables defined earlier in the list
    assert names.index("KAFKA_SASL_PASSWORD") < names.index(jaas) and names.index("KAFKA_SASL_USERNAME") < names.index(jaas)


def test_topic_job_gets_the_client_security_settings(secure_messaging):
    cm = next(d for d in secure_messaging if d["kind"] == "ConfigMap" and d["metadata"]["name"].startswith("kafka-client-security"))
    assert cm["data"] == {"KAFKA_SECURITY_PROTOCOL": "SASL_SSL", "KAFKA_SASL_MECHANISM": "SCRAM-SHA-512", "KAFKA_SSL_CA_LOCATION": "/etc/kafka-ca/ca.crt"}
    job = next(d for d in secure_messaging if d["kind"] == "Job" and d["metadata"]["name"] == "kafka-create-topics")
    assert any(r.get("configMapRef", {}).get("name", "").startswith("kafka-client-security") for r in job["spec"]["template"]["spec"]["containers"][0]["envFrom"])


def test_the_lab_broker_stays_plaintext_and_the_threat_model_says_so():
    base = (ROOT / "platform/foundation/integration/message-broker/01-kafka.yaml").read_text()
    assert "PLAINTEXT:PLAINTEXT" in base and "SASL" not in base
    row = next(line for line in (ROOT / "docs/security/threat-model.md").read_text().splitlines() if line.startswith("| T15 "))
    assert "lab" in row.lower() and "SCRAM" in row and "MSK" in row


def test_rendering_in_tests_never_touches_the_repository_rendered_directories(prod_rendered, aws_rendered):
    """The fixtures write into isolated copies; the checked-out targets keep their own rendered files."""
    for target in ("eks-oss", "aws-managed"):
        real = ROOT / "platform/targets" / target / "rendered"
        isolated = (prod_rendered if target == "eks-oss" else aws_rendered) / "rendered"
        assert isolated.exists() and real.resolve() != isolated.resolve()
        assert not str(isolated).startswith(str(ROOT / "platform"))


@pytest.mark.parametrize("overlay", ["feast/test", "feast/prod"])
def test_eks_oss_feast_redis_keeps_features_and_readiness_state_on_a_volume(prod_rendered, overlay):
    """A Redis pod replacement must not empty the online features and the readiness state."""
    docs = _build(prod_rendered / overlay)
    redis = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "feast-redis")
    command = redis["spec"]["template"]["spec"]["containers"][0]["command"]
    assert "--appendonly" in command and command[command.index("--appendonly") + 1] == "yes"
    volumes = redis["spec"]["template"]["spec"]["volumes"]
    assert any(v.get("persistentVolumeClaim", {}).get("claimName") == "feast-redis-data" for v in volumes)
    assert redis["spec"]["strategy"]["type"] == "Recreate"
