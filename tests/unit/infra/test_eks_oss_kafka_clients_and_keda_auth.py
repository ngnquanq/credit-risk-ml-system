"""eks-oss prod Kafka clients speak SASL_SSL, Flink state is on MinIO (aws-managed keeps S3), KEDA authenticates on the prod targets."""

import re

import pytest
import yaml

from test_irsa_and_kafka_security import AWS, EKS, ROOT, _build, aws_rendered, prod_rendered  # noqa: F401  (fixtures)

KEDA = ROOT / "platform/foundation/keda"
CLIENT_OVERLAYS = ("consumers/prod", "decision-recorder/prod", "feast/prod", "flink")
CLIENT_ENV = {"KAFKA_SECURITY_PROTOCOL": "SASL_SSL", "KAFKA_SASL_MECHANISM": "SCRAM-SHA-512", "KAFKA_SSL_CA_LOCATION": "/etc/kafka-ca/ca.crt"}


def _pods(docs):
    for d in docs:
        spec = d.get("spec") or {}
        if d["kind"] in ("Deployment", "StatefulSet", "Job"):
            yield d["metadata"]["name"], spec["template"]["spec"]
        elif d["kind"] == "CronJob":
            yield d["metadata"]["name"], spec["jobTemplate"]["spec"]["template"]["spec"]


def _security(docs):
    return {d["metadata"]["namespace"]: d["data"] for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "kafka-client-security"}


@pytest.mark.parametrize("overlay", CLIENT_OVERLAYS)
@pytest.mark.usefixtures("prod_rendered")
def test_every_eks_oss_prod_client_overlay_has_tls_scram_clients(overlay):
    docs = _build(EKS / overlay)
    security = _security(docs)
    assert security, overlay
    assert all(data == CLIENT_ENV for data in security.values())
    clients = [(n, pod) for n, pod in _pods(docs) if any("kafka-client-security" in str(c.get("envFrom", [])) for c in pod["containers"])]
    assert clients, overlay
    for name, pod in clients:
        # the CA is mounted where KAFKA_SSL_CA_LOCATION points, and the SCRAM user comes from the Secret
        assert any(v.get("configMap", {}).get("name") == "kafka-ca" for v in pod.get("volumes", [])), name
        assert any(m["mountPath"] == "/etc/kafka-ca" for c in pod["containers"] for m in c.get("volumeMounts", [])), name
        assert any("kafka-client-credentials" in str(c.get("envFrom", [])) for c in pod["containers"]), name
    assert "PLAINTEXT" not in yaml.safe_dump(docs).replace("PLAINTEXT_", "") or overlay == "flink"


@pytest.mark.usefixtures("prod_rendered")
def test_the_bootstrap_is_the_sasl_ssl_listener_the_certificate_names():
    endpoints = (ROOT / "platform/config/endpoints/endpoints.env").read_text()
    bootstrap = re.search(r"^KAFKA_BOOTSTRAP_SERVERS=(.+)$", endpoints, re.M).group(1)
    host, port = bootstrap.rsplit(":", 1)
    cert = next(d for d in _build(EKS / "messaging/prod") if d["kind"] == "Certificate")
    assert host in cert["spec"]["dnsNames"] and port == "9092"


@pytest.mark.usefixtures("prod_rendered")
def test_credentials_secret_exists_for_each_client_namespace():
    secrets = {}
    for overlay in ("messaging/prod", "decision-recorder/prod", "feast/prod"):
        for d in _build(EKS / overlay):
            if d["kind"] == "ExternalSecret" and d["metadata"]["name"] == "kafka-client-credentials":
                secrets[d["metadata"]["namespace"]] = True
    assert set(secrets) == {"data-services", "api-gateway", "feature-registry"}


@pytest.mark.usefixtures("prod_rendered")
def test_eks_oss_flink_state_is_minio_and_carries_no_irsa():
    docs = _build(EKS / "flink")
    text = yaml.safe_dump(docs)
    assert "flink-state-minio" in text and "WebIdentityTokenCredentialsProvider" not in text
    assert any(d["kind"] == "PersistentVolumeClaim" for d in docs)
    sa = [d for d in docs if d["kind"] == "ServiceAccount"]
    assert all("eks.amazonaws.com/role-arn" not in (d["metadata"].get("annotations") or {}) for d in sa)


@pytest.mark.usefixtures("aws_rendered")
def test_aws_managed_flink_keeps_s3_with_irsa():
    managed = yaml.safe_dump(_build(AWS / "flink/prod"))
    assert "WebIdentityTokenCredentialsProvider" in managed and "s3://flink-state/checkpoints" in managed and "flink-state-minio" not in managed
    assert "eks.amazonaws.com/role-arn" in managed


@pytest.mark.usefixtures("aws_rendered")
def test_aws_managed_prod_clients_use_msk_settings_without_a_ca():
    docs = _build(AWS / "feast/prod")
    security = _security(docs)
    assert list(security) == ["feature-registry"]
    assert security["feature-registry"] == {"KAFKA_SECURITY_PROTOCOL": "SASL_SSL", "KAFKA_SASL_MECHANISM": "SCRAM-SHA-512"}
    assert sum(1 for d in docs if d["kind"] == "ExternalSecret" and d["metadata"]["name"] == "kafka-client-credentials") == 1


# ---- KEDA on the prod targets ------------------------------------------------------------------------------------

@pytest.mark.parametrize("path", [EKS / "keda-prod", AWS / "keda-prod"])
def test_prod_scaled_objects_authenticate_with_the_consumers_secret(path):
    docs = _build(path)
    auths = {d["metadata"]["namespace"]: d for d in docs if d["kind"] == "TriggerAuthentication"}
    assert set(auths) == {"data-services", "api-gateway"}
    for auth in auths.values():
        refs = {r["parameter"]: r for r in auth["spec"]["secretTargetRef"]}
        assert refs["username"] == {"parameter": "username", "name": "kafka-client-credentials", "key": "KAFKA_SASL_USERNAME"}
        assert refs["password"]["key"] == "KAFKA_SASL_PASSWORD" and refs["password"]["name"] == "kafka-client-credentials"
    scaled = [d for d in docs if d["kind"] == "ScaledObject"]
    assert {d["metadata"]["name"] for d in scaled} == {"bureau-consumer", "feature-consumer", "decision-recorder"}
    for obj in scaled:
        for trigger in obj["spec"]["triggers"]:
            assert trigger["authenticationRef"]["name"] == "kafka-scram" and trigger["metadata"]["sasl"] == "scram_sha512" and trigger["metadata"]["tls"] == "enable"


def test_internal_ca_is_passed_on_eks_oss_only():
    eks = [d for d in _build(EKS / "keda-prod") if d["kind"] == "TriggerAuthentication"]
    assert all(any(r["parameter"] == "ca" for r in d["spec"]["secretTargetRef"]) for d in eks)
    assert {d["metadata"]["namespace"] for d in _build(EKS / "keda-prod") if d["kind"] == "Certificate"} == {"data-services", "api-gateway"}
    managed = [d for d in _build(AWS / "keda-prod") if d["kind"] == "TriggerAuthentication"]
    assert not any(r["parameter"] == "ca" for d in managed for r in d["spec"]["secretTargetRef"])


def test_the_lab_scaled_objects_stay_unauthenticated():
    text = yaml.safe_dump(_build(KEDA / "scaledobjects"))
    assert "authenticationRef" not in text and "TriggerAuthentication" not in text and "scram" not in text
