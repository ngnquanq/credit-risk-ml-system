"""Target aws-managed (P3): renderer, kustomize overlays (MSK, RDS, ElastiCache settings on top of target eks-oss) and secrets loader."""

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
TARGET = ROOT / "platform/targets/aws-managed"
EKS_OSS = ROOT / "platform/targets/eks-oss"
TF = ROOT / "infra/terraform/targets/aws-managed"
RENDERED = TARGET / "rendered"
EKS_RENDERED = EKS_OSS / "rendered"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


render_outputs = _load("aws_managed_render_outputs", TF / "render_outputs.py")
put_secrets = _load("aws_managed_put_secrets", TF / "put_secrets.py")

kubectl = pytest.mark.skipif(shutil.which("kubectl") is None, reason="kubectl not installed")

BOOTSTRAP = "b-1.crs.abc123.c2.kafka.us-east-1.amazonaws.com:9096,b-2.crs.abc123.c2.kafka.us-east-1.amazonaws.com:9096"
RDS = "crs-aws-managed-ops.abc123.us-east-1.rds.amazonaws.com"
REDIS = "master.crs-aws-managed-feast.abc123.use1.cache.amazonaws.com"
SAMPLE = {
    "region": {"value": "us-east-1"},
    "cluster_name": {"value": "crs-aws-managed"},
    "bucket_names": {"value": {"loan-documents": "loan-documents", "feast-registry": "feast-registry", "triton-models": "triton-models"}},
    "kms_aliases": {"value": {"pii-kek": "alias/crs-pii-kek"}},
    "emulator_endpoint": {"value": "https://192.168.49.50:9297"},
    "irsa_role_arns": {"value": {"api-service": "arn:aws:iam::123456789012:role/crs-api-service", "promoter": "arn:aws:iam::123456789012:role/crs-promoter",
                                 "triton": "arn:aws:iam::123456789012:role/crs-triton"}},
    "irsa_service_accounts": {"value": {"api-service": "api-gateway/api-service", "promoter": "model-serving/promoter", "triton": "model-serving/triton"}},
    "ecr_repository_urls": {"value": {"promoter": "123456789012.dkr.ecr.us-east-1.amazonaws.com/crs/promoter"}},
    "rds_address": {"value": RDS},
    "rds_port": {"value": 5432},
    "rds_db_name": {"value": "operations"},
    "msk_bootstrap_brokers_sasl_scram": {"value": BOOTSTRAP},
    "msk_replication_factor": {"value": 3},
    "msk_min_insync_replicas": {"value": 2},
    "redis_primary_endpoint": {"value": REDIS},
    "redis_port": {"value": 6379},
}


def _snapshot(path: Path):
    if not path.exists():
        return None
    backup = path.parent / f"{path.name}.keep"
    shutil.copytree(path, backup, dirs_exist_ok=True)
    return backup


def _restore(path: Path, backup):
    for item in path.iterdir():
        if item.name != ".gitignore":
            shutil.rmtree(item) if item.is_dir() else item.unlink()
    if backup:
        shutil.copytree(backup, path, dirs_exist_ok=True)
        shutil.rmtree(backup)


@pytest.fixture(scope="module")
def rendered():
    """Render sample outputs into both generated folders (git-ignored), and put them back afterwards."""
    backups = [(RENDERED, _snapshot(RENDERED)), (EKS_RENDERED, _snapshot(EKS_RENDERED))]
    yield
    for path, backup in backups:
        _restore(path, backup)


def _render(env: str):
    for name, text in render_outputs.render(SAMPLE, env).items():
        (RENDERED / name).parent.mkdir(parents=True, exist_ok=True)
        (RENDERED / name).write_text(text)
    for name, text in render_outputs.eks_oss.render(SAMPLE, env, object_store="s3").items():
        (EKS_RENDERED / name).parent.mkdir(parents=True, exist_ok=True)
        (EKS_RENDERED / name).write_text(text)
    for stale in ("irsa", "ecr-images"):
        if env == "test":
            shutil.rmtree(EKS_RENDERED / stale, ignore_errors=True)
    if env == "test":
        shutil.rmtree(RENDERED / "ops-postgres", ignore_errors=True)


def _build(path: str) -> list[dict]:
    out = subprocess.run(["kubectl", "kustomize", "--load-restrictor", "LoadRestrictionsNone", str(TARGET / path)], capture_output=True, text=True)
    assert out.returncode == 0, f"{path}: {out.stderr}"
    return [d for d in yaml.safe_load_all(out.stdout) if d]


OVERLAYS = [
    "shared-config", "api", "feast", "scoring", "monitoring", "flink", "consumers", "decision-recorder", "cdc", "messaging",
]


def _pod_specs(docs):
    for d in docs:
        spec = d.get("spec") or {}
        if d["kind"] in ("Deployment", "Job"):
            yield d["metadata"]["name"], spec["template"]["spec"]
        elif d["kind"] == "CronJob":
            yield d["metadata"]["name"], spec["jobTemplate"]["spec"]["template"]["spec"]
        elif d["kind"] == "Service" and d["apiVersion"].startswith("serving.knative.dev"):
            yield d["metadata"]["name"], spec["template"]["spec"]


def _kind(docs, kind, name=None):
    return [d for d in docs if d["kind"] == kind and (name is None or d["metadata"]["name"] == name)]


def _env(pod, container=0):
    return {e["name"]: e.get("value") for e in pod["containers"][container].get("env", [])}


@kubectl
@pytest.mark.parametrize("env", ["test", "prod"])
def test_every_overlay_builds_and_pins_every_image(rendered, env):
    _render(env)
    for overlay in OVERLAYS:
        path = f"{overlay}/{env}"
        if not (TARGET / path).is_dir():
            path = overlay
        for name, pod in _pod_specs(_build(path)):
            for container in pod.get("initContainers", []) + pod["containers"]:
                image = container["image"]
                tag = image.rsplit("/", 1)[-1]
                assert ("@sha256:" in image) or (":" in tag and not tag.endswith(":latest")) or "dev.local" in image, f"{overlay} {name}: {image}"


@kubectl
def test_shared_endpoints_point_kafka_at_msk_and_prod_also_postgres_and_redis(rendered):
    _render("test")
    maps = [d for d in _build("shared-config/test") if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "shared-endpoints"]
    assert len(maps) >= 6
    for cm in maps:
        assert cm["data"]["KAFKA_BOOTSTRAP_SERVERS"] == BOOTSTRAP
        # emulator RDS and ElastiCache are Terraform-only: the workloads keep the in-cluster ones
        assert cm["data"]["OPS_DB_HOST"].startswith("ops-postgres")
        assert cm["data"]["FEAST_REDIS_HOST"].startswith("feast-redis")
        assert cm["data"]["SERVING_MINIO_URL"] == "https://192.168.49.50:9297"  # target aws-managed points the object stores at S3
    _render("prod")
    for cm in [d for d in _build("shared-config/prod") if d["metadata"]["name"] == "shared-endpoints"]:
        assert cm["data"]["KAFKA_BOOTSTRAP_SERVERS"] == BOOTSTRAP
        assert cm["data"]["OPS_DB_HOST"] == RDS
        assert cm["data"]["FEAST_REDIS_HOST"] == REDIS


@kubectl
@pytest.mark.parametrize("env", ["test", "prod"])
def test_kafka_clients_get_sasl_scram_over_tls(rendered, env):
    _render(env)
    for overlay in ("feast", "monitoring", "flink", "consumers", "decision-recorder", "messaging"):
        path = f"{overlay}/{env}" if (TARGET / overlay / env).is_dir() else overlay
        docs = _build(path)
        security = {d["metadata"]["namespace"]: d["data"] for d in _kind(docs, "ConfigMap", "kafka-client-security")}
        assert security, overlay
        for data in security.values():
            assert data["KAFKA_SECURITY_PROTOCOL"] == "SASL_SSL" and data["KAFKA_SASL_MECHANISM"] == "SCRAM-SHA-512"
            assert ("KAFKA_SSL_CA_LOCATION" in data) == (env == "test"), "prod uses the system CA store, test the emulator CA"
        users = [name for name, pod in _pod_specs(docs)
                 if any("kafka-client-security" in str(c.get("envFrom", [])) for c in pod["containers"])]
        assert users, overlay


@kubectl
def test_feast_prod_uses_elasticache_with_tls_and_no_in_cluster_redis(rendered):
    _render("prod")
    docs = _build("feast/prod")
    assert not _kind(docs, "Deployment", "feast-redis") and not _kind(docs, "Service", "feast-redis")
    assert not _kind(docs, "PersistentVolumeClaim", "feast-redis-data")
    assert _kind(docs, "ConfigMap", "feast-config")[0]["data"]["FEAST_REDIS_SSL"] == "true"
    store = _kind(docs, "ConfigMap", "feast-store-config")[0]["data"]["feature_store.yaml"]
    assert f"connection_string: {REDIS}:6379,ssl=${{FEAST_REDIS_SSL}}" in store
    assert "password=${FEAST_REDIS_PASSWORD}" in store
    _render("test")
    docs = _build("feast/test")
    assert _kind(docs, "Deployment", "feast-redis")  # test keeps the in-cluster Redis
    assert _kind(docs, "ConfigMap", "feast-config")[0]["data"]["FEAST_REDIS_SSL"] == "false"


@kubectl
@pytest.mark.parametrize("env", ["test", "prod"])
def test_scoring_knative_resources_use_the_kafka_auth_secret(rendered, env):
    _render(env)
    docs = _build(f"scoring/{env}")
    (source,) = _kind(docs, "KafkaSource")
    assert source["spec"]["net"]["sasl"]["enable"] and source["spec"]["net"]["tls"]["enable"]
    assert source["spec"]["bootstrapServers"] == BOOTSTRAP.split(",")
    for sink in _kind(docs, "KafkaSink"):
        assert sink["spec"]["auth"]["secret"]["ref"]["name"] == "knative-kafka-auth"
        assert sink["spec"]["bootstrapServers"] == BOOTSTRAP.split(",")
    has_redis_tls = bool(_kind(docs, "ConfigMap", "feast-redis-client"))
    assert has_redis_tls == (env == "prod")
    assert bool(_kind(docs, "ExternalSecret", "feast-redis-auth")) == (env == "prod")


@kubectl
def test_monitoring_gets_kafka_credentials_in_kserve(rendered):
    _render("prod")
    (secret,) = _kind(_build("monitoring/prod"), "ExternalSecret", "kafka-client-credentials")
    assert secret["metadata"]["namespace"] == "kserve"
    assert {d["secretKey"] for d in secret["spec"]["data"]} == {"KAFKA_SASL_USERNAME", "KAFKA_SASL_PASSWORD"}


@kubectl
def test_debezium_on_rds_in_prod_and_on_the_in_cluster_database_in_test(rendered):
    _render("prod")
    docs = _build("cdc/prod")
    config = _kind(docs, "ConfigMap", "cdc-config")[0]["data"]
    assert config["CDC_REPLICATION_MODE"] == "rds"
    assert config["CDC_DB_SSLMODE"] == "verify-full"
    assert config["CDC_DB_SSLROOTCERT"] == "/etc/aws-rds-ca/global-bundle.pem"
    assert any(d["kind"] == "ConfigMap" and d["metadata"]["name"] == "aws-rds-ca" for d in docs)
    assert config["CONFIG_STORAGE_REPLICATION_FACTOR"] == "3"
    (service,) = _kind(docs, "Service", "ops-postgres")
    assert service["spec"] == {"type": "ExternalName", "externalName": RDS}
    pod = dict(_pod_specs(docs))["debezium-connect"]
    envs = _env(pod)
    assert envs["CONNECT_SECURITY_PROTOCOL"] == "SASL_SSL" and envs["CONNECT_SASL_MECHANISM"] == "SCRAM-SHA-512"
    assert any(v.get("configMap", {}).get("name") == "aws-rds-ca" for v in pod["volumes"])
    assert any(v.get("configMap", {}).get("name") == "kafka-ca" for v in pod["volumes"])
    container = next(c for c in pod["containers"] if c["name"] == "debezium")
    assert {"name": "aws-rds-ca", "mountPath": "/etc/aws-rds-ca", "readOnly": True} in container["volumeMounts"]
    assert {"name": "kafka-ca", "mountPath": "/etc/kafka-ca", "readOnly": True} in container["volumeMounts"]
    _render("test")
    docs = _build("cdc/test")
    test_config = _kind(docs, "ConfigMap", "cdc-config")[0]["data"]
    assert test_config["CDC_REPLICATION_MODE"] == "alter-role"
    assert "CDC_DB_SSLMODE" not in test_config and "CDC_DB_SSLROOTCERT" not in test_config
    assert not any(d["kind"] == "ConfigMap" and d["metadata"]["name"] == "aws-rds-ca" for d in docs)
    assert not _kind(docs, "Service", "ops-postgres")


def test_cdc_role_job_uses_the_rds_endpoint_hostname_and_ca_for_verified_tls():
    job = yaml.safe_load((ROOT / "platform/storage/operational-db/cdc-role-job.yaml").read_text())
    pod = job["spec"]["template"]["spec"]
    container = pod["containers"][0]
    env = {item["name"]: item for item in container["env"]}
    assert env["PGSSLROOTCERT"]["value"] == "/etc/aws-rds-ca/global-bundle.pem"
    assert env["OPS_DB_HOST"]["valueFrom"]["configMapKeyRef"]["key"] == "OPS_DB_HOST"
    assert '"${OPS_DB_HOST:-ops-postgres}"' in container["command"][-1]
    assert any(v["name"] == "aws-rds-ca" and v["configMap"]["optional"] for v in pod["volumes"])


@kubectl
def test_topic_job_uses_the_cluster_replication_factor(rendered):
    _render("prod")
    (job,) = _kind(_build("messaging/prod"), "Job", "kafka-create-topics")
    assert _env(job["spec"]["template"]["spec"])["TOPIC_REPLICATION_FACTOR"] == "3"
    _render("test")
    _build("messaging/test")


@kubectl
def test_database_tls_in_prod_only(rendered):
    _render("prod")
    api = _kind(_build("api/prod"), "ConfigMap", "api-config")[0]["data"]
    assert api["APP_OPS_DB_SSLMODE"] == "require"
    assert api["APP_PII_KEY_PROVIDER"] == "kms"  # target eks-oss's pieces are reused
    recorder = dict(_pod_specs(_build("decision-recorder/prod")))["decision-recorder"]
    assert _env(recorder)["PGSSLMODE"] == "require"
    _render("test")
    assert _kind(_build("api/test"), "ConfigMap", "api-config")[0]["data"]["APP_OPS_DB_SSLMODE"] == "disable"
    assert "PGSSLMODE" not in _env(dict(_pod_specs(_build("decision-recorder/test")))["decision-recorder"])


@kubectl
def test_prod_keeps_the_irsa_roles_and_ecr_images_of_target_eks_oss(rendered):
    _render("prod")
    api_sa = [d for d in _build("api/prod") if d["kind"] == "ServiceAccount" and d["metadata"]["name"] == "api-service"]
    assert api_sa and api_sa[0]["metadata"]["annotations"]["eks.amazonaws.com/role-arn"].endswith("role/crs-api-service")


def test_renderer_writes_prod_only_files_in_prod_and_removes_them_for_test(tmp_path):
    prod = render_outputs.render(SAMPLE, "prod")
    assert "cdc-config/global-bundle.pem" in prod
    assert prod["cdc-config/global-bundle.pem"].startswith("-----BEGIN CERTIFICATE-----")
    assert "aws-rds-ca" in prod["cdc-config/kustomization.yaml"]
    assert {"ops-postgres/kustomization.yaml", "ops-postgres/service.yaml"} <= set(prod)
    test = render_outputs.render(SAMPLE, "test")
    assert "cdc-config/global-bundle.pem" not in test
    assert not any(name.startswith("ops-postgres") for name in test)
    out = tmp_path / "out"
    render_outputs.write(prod, out, ("ops-postgres",))
    render_outputs.write(test, out, ("ops-postgres",))
    assert not (out / "ops-postgres").exists()
    config = dict(line.split("=", 1) for line in test["target-config.env"].splitlines())
    assert config["KAFKA_BOOTSTRAP_SERVERS"] == BOOTSTRAP and config["TOPIC_REPLICATION_FACTOR"] == "3"


def test_renderer_refuses_prod_without_managed_endpoints():
    broken = {k: v for k, v in SAMPLE.items() if k != "rds_address"}
    with pytest.raises(ValueError, match="rds_address"):
        render_outputs.render(broken, "prod")
    with pytest.raises(ValueError, match="msk_bootstrap"):
        render_outputs.render({k: v for k, v in SAMPLE.items() if not k.startswith("msk_")}, "test")


def test_renderer_reuses_the_eks_oss_renderer_unchanged():
    eks = render_outputs.eks_oss.render(SAMPLE, "prod")
    assert {"target-config.env", "shared-endpoints/kustomization.yaml", "api-config/kustomization.yaml", "irsa/kustomization.yaml"} <= set(eks)
    assert render_outputs.EKS_OSS_RENDERER == ROOT / "infra/terraform/targets/eks-oss/render_outputs.py"


def test_put_secrets_leaves_out_what_terraform_writes():
    assert not set(put_secrets.TERRAFORM_OWNED) & set(put_secrets.SOURCES)
    assert set(put_secrets.TERRAFORM_OWNED) <= set(put_secrets.eks_oss.SOURCES.keys())
    assert "data-services/db-secrets" in put_secrets.SOURCES  # OPS_DB_PASSWORD still comes from the env files
    payloads, _ = put_secrets.eks_oss.build_payloads({"OPS_DB_PASSWORD": "x", "KAFKA_SASL_USERNAME": "u", "KAFKA_SASL_PASSWORD": "p"})
    assert "data-services/kafka-client-credentials" in payloads  # sanity: the eks-oss loader would have written it
    put_secrets.eks_oss.SOURCES = put_secrets.SOURCES
    payloads, _ = put_secrets.eks_oss.build_payloads({"OPS_DB_PASSWORD": "x", "KAFKA_SASL_USERNAME": "u", "KAFKA_SASL_PASSWORD": "p"})
    assert "data-services/kafka-client-credentials" not in payloads
