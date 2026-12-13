"""Transport security, service accounts and the secrets operator: manifests and shared helper copies."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
CANONICAL = ROOT / "libs/transport_security/kafka_security.py"


def _docs(path):
    return [d for d in yaml.safe_load_all((ROOT / path).read_text()) if d]


def test_kafka_security_copies_are_identical():
    # The Feast and Flink images are built from their own folders, so each carries a copy of the helper.
    for copy in ("services/feature-store/feast_repo/kafka_security.py", "services/stream-features/flink/jobs/kafka_security.py"):
        assert (ROOT / copy).read_text() == CANONICAL.read_text(), copy


def test_images_that_import_the_helpers_copy_them():
    feast = (ROOT / "services/feature-store/feast_repo/Dockerfile").read_text()
    assert "kafka_security.py" in feast and "redis_security.py" in feast
    # services/loan-api/src/entrypoints/Dockerfile must COPY libs/transport_security: checked by the lead (P1-A's folder).


def test_kafka_client_manifests_read_security_from_optional_sources_only():
    # Absent ConfigMap/Secret means PLAINTEXT, so the running stack is unchanged.
    for path in (
        "services/loan-api/deploy/consumers/01-query-services.yaml",
        "services/loan-api/deploy/decision-recorder/09-decision-recorder.yaml",
        "services/feature-store/deploy/feast-stream-deployment.yaml",
        "services/stream-features/deploy/02-flink-submit-cdc.yaml",
        "services/stream-features/deploy/03-flink-submit-bureau.yaml",
        "platform/foundation/integration/message-broker/04-kafka-init.yaml",
    ):
        text = (ROOT / path).read_text()
        assert "kafka-client-security, optional: true" in text, path
        assert "kafka-client-credentials, optional: true" in text, path


def test_knative_role_reads_one_named_secret_with_get_only():
    role = next(d for d in _docs("platform/ml/knative/kafka-rbac.yaml") if d["kind"] == "Role")
    rules = [r for r in role["rules"] if "secrets" in r["resources"]]
    assert len(rules) == 1
    assert rules[0]["verbs"] == ["get"] and rules[0]["resourceNames"] == ["knative-kafka-auth"]


def test_knative_component_reads_the_secret_the_role_allows():
    text = (ROOT / "platform/ml/knative/components/kafka-auth/kustomization.yaml").read_text()
    assert set(re.findall(r"name: (knative-kafka-auth|[a-z-]+auth)\b", text)) == {"knative-kafka-auth"}
    assert "kafka-auth" not in (ROOT / "services/scoring/deploy/kustomization.yaml").read_text()


def test_every_workload_that_talks_to_kafka_or_aws_has_its_own_service_account():
    expected = {
        "services/loan-api/deploy/consumers/01-query-services.yaml": {"bureau-consumer", "feature-consumer"},
        "services/loan-api/deploy/decision-recorder/09-decision-recorder.yaml": {"decision-recorder", "audit-verify"},
        "services/feature-store/deploy/feast-stream-deployment.yaml": {"feast-stream"},
        "services/feature-store/deploy/feast-apply-job.yaml": {"feast-apply"},
        "services/stream-features/deploy/02-flink-submit-cdc.yaml": {"flink-submit"},
        "services/stream-features/deploy/03-flink-submit-bureau.yaml": {"flink-submit"},
        "platform/foundation/integration/cdc/01-debezium.yaml": {"debezium-connect"},
        "platform/foundation/integration/message-broker/04-kafka-init.yaml": {"kafka-create-topics"},
    }
    for path, names in expected.items():
        used = set(re.findall(r"serviceAccountName: (\S+)", (ROOT / path).read_text()))
        assert used == names, path
    declared = set()
    for path in (
        "services/loan-api/deploy/consumers/serviceaccounts.yaml",
        "services/loan-api/deploy/decision-recorder/serviceaccounts.yaml",
        "services/feature-store/deploy/serviceaccounts.yaml",
        "services/stream-features/deploy/serviceaccounts.yaml",
        "platform/foundation/integration/cdc/01-debezium.yaml",
        "platform/foundation/integration/message-broker/04-kafka-init.yaml",
    ):
        for d in _docs(path):
            if d["kind"] == "ServiceAccount":
                assert d["automountServiceAccountToken"] is False, d["metadata"]["name"]
                assert "annotations" not in d["metadata"], "the IRSA annotation belongs in a target overlay"
                declared.add(d["metadata"]["name"])
    assert declared >= set().union(*expected.values())


def _all_external_secrets():
    """The always-on mappings plus the optional ExternalSecrets of the components that switch a feature on."""
    out = list(_docs("platform/foundation/external-secrets/secret-mappings/external-secrets.yaml"))
    for path in sorted((ROOT / "platform/foundation/external-secrets/components").glob("*/external-secret.yaml")):
        out.extend(_docs(str(path.relative_to(ROOT))))
    return out


def test_optional_external_secrets_are_not_in_the_always_on_mappings():
    always = {d["spec"]["target"]["name"] for d in _docs("platform/foundation/external-secrets/secret-mappings/external-secrets.yaml")}
    assert not always & {"kafka-client-credentials", "knative-kafka-auth", "feast-redis-auth", "feast-redis-server-auth", "audit-secrets", "drift-discord"}


def test_external_secrets_cover_the_secrets_in_the_docs_table():
    doc = (ROOT / "docs/security/configuration-and-secrets.md").read_text()
    table = doc.split("## Secrets today")[1].split("##")[0]
    rows = re.findall(r"^\| `([a-z0-9-]+)`(?:, `[a-z0-9-]+`)* \|", table, re.M)
    produced = {d["spec"]["target"]["name"] for d in _all_external_secrets()}
    missing = {r for r in rows if r not in produced}
    assert not missing, f"no ExternalSecret for {sorted(missing)}"
    assert {"audit-secrets", "ops-db-credentials"} <= produced


def test_external_secrets_keep_the_keys_pods_read():
    by_name = {}
    for d in _all_external_secrets():
        by_name.setdefault(d["spec"]["target"]["name"], set()).update(x["secretKey"] for x in d["spec"].get("data", []))
    assert by_name["api-secrets"] == {"OPS_DB_PASSWORD", "MINIO_ACCESS_KEY", "MINIO_SECRET_KEY", "APP_PII_KEKS", "APP_PII_HMAC_KEY",
                                      "API_DB_PASSWORD", "RECORDER_DB_PASSWORD"}
    assert by_name["audit-secrets"] == {"verifier-dsn", "writer-url", "reader-url"}
    assert by_name["feast-registry-writer"] == {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"}
    assert by_name["knative-kafka-auth"] >= {"protocol", "sasl.mechanism", "user", "password"}


def test_secret_store_uses_static_keys_and_no_endpoint_in_git():
    store = _docs("platform/foundation/external-secrets/stores/cluster-secret-store.yaml")[0]
    aws = store["spec"]["provider"]["aws"]
    assert aws["service"] == "SecretsManager" and "secretRef" in aws["auth"] and "jwt" not in aws["auth"]
    component = (ROOT / "platform/foundation/external-secrets/components/emulator-endpoint/kustomization.yaml").read_text()
    assert not re.search(r"https?://\d", component)
    assert "AWS_SECRETSMANAGER_ENDPOINT" in component and "AWS_STS_ENDPOINT" in component and "AWS_CA_BUNDLE" in component


def test_operator_manifest_is_pinned_and_in_the_file_name():
    vendored = list((ROOT / "platform/foundation/external-secrets/vendor").glob("*.yaml"))
    assert [p.name for p in vendored] == ["v2.15.0-external-secrets.yaml"]
    text = vendored[0].read_text()
    assert "image: ghcr.io/external-secrets/external-secrets:v2.15.0" in text and ":latest" not in text


def test_pgbouncer_password_is_in_a_secret_not_a_configmap():
    template = (ROOT / "platform/storage/operational-db/05-pgbouncer-config.yaml.template").read_text()
    assert re.search(r"^kind: Secret$", template, re.M) and not re.search(r"^kind: ConfigMap$", template, re.M)
    deployment = (ROOT / "platform/storage/operational-db/06-pgbouncer.yaml").read_text()
    assert "secretName: pgbouncer-config" in deployment and "configMap" not in deployment


def test_cdc_role_defaults_to_alter_role_and_can_use_rds_replication():
    job = (ROOT / "platform/storage/operational-db/cdc-role-job.yaml").read_text()
    assert 'CDC_REPLICATION_MODE:-alter-role' in job
    assert 'CDC_ROLE_ATTRS="LOGIN REPLICATION"' in job
    assert "GRANT rds_replication TO debezium_cdc" in job
    config = next(d for d in _docs("platform/foundation/integration/cdc/01-debezium.yaml") if d["kind"] == "ConfigMap")
    assert config["data"]["CDC_REPLICATION_MODE"] == "alter-role"


def test_new_targets_exist_and_no_existing_target_applies_the_operator():
    makefile = "\n".join(path.read_text() for path in sorted((ROOT / "make").glob("*.mk")))
    assert re.search(r"^k8s-external-secrets:", makefile, re.M) and re.search(r"^k8s-transport-ca:", makefile, re.M)
    others = re.sub(r"^k8s-external-secrets:.*?(?=^\S)", "", makefile, flags=re.M | re.S)
    # Target eks-oss installs the operator on purpose (its own target, not part of any existing one).
    others = re.sub(r"^k8s-target-eks-oss(?:-eso)?:.*?(?=^\S|\Z)", "", others, flags=re.M | re.S)
    # Component, store and mapping paths are fine elsewhere; only the operator root must stay in its own target.
    assert not re.search(r"-k platform/foundation/external-secrets/?(?=\s|$)", others, re.M)


def test_kafka_init_job_security_config_matches_the_shared_module(monkeypatch):
    """The Job inlines its own security_config (it runs in a vendor image with no repo code); it must not drift."""
    import textwrap
    import yaml

    from transport_security.kafka_security import kafka_client_config

    manifest = yaml.safe_load((ROOT / "platform/foundation/integration/message-broker/04-kafka-init.yaml").read_text().split("\n---")[0])
    source = textwrap.dedent(manifest["data"]["create_topics.py"])
    inline = source[source.index("def security_config"):source.index("def create_topics")]
    namespace = {"os": __import__("os")}
    exec(inline, namespace)
    cases = [
        {},
        {"KAFKA_SECURITY_PROTOCOL": "SSL", "KAFKA_SSL_CA_LOCATION": "/ca.pem"},
        {"KAFKA_SECURITY_PROTOCOL": "sasl_ssl", "KAFKA_SASL_USERNAME": "u", "KAFKA_SASL_PASSWORD": "p"},
        {"KAFKA_SECURITY_PROTOCOL": "SASL_SSL", "KAFKA_SASL_MECHANISM": "SCRAM-SHA-256", "KAFKA_SASL_USERNAME": "u",
         "KAFKA_SASL_PASSWORD": "p", "KAFKA_SSL_CA_LOCATION": "/ca.pem"},
    ]
    for env in cases:
        for key in list(__import__("os").environ):
            if key.startswith("KAFKA_"):
                monkeypatch.delenv(key)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        assert namespace["security_config"]() == kafka_client_config(env), env


def test_kafka_init_job_rejects_a_sasl_mechanism_the_shared_module_rejects(monkeypatch):
    import textwrap
    import pytest
    import yaml

    manifest = yaml.safe_load((ROOT / "platform/foundation/integration/message-broker/04-kafka-init.yaml").read_text().split("\n---")[0])
    source = textwrap.dedent(manifest["data"]["create_topics.py"])
    namespace = {"os": __import__("os")}
    exec(source[source.index("def security_config"):source.index("def create_topics")], namespace)
    for key, value in {"KAFKA_SECURITY_PROTOCOL": "SASL_SSL", "KAFKA_SASL_MECHANISM": "PLAIN",
                       "KAFKA_SASL_USERNAME": "u", "KAFKA_SASL_PASSWORD": "p"}.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(ValueError):
        namespace["security_config"]()
