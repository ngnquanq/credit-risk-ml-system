"""eks-oss prod: Knative eventing (KafkaSource, KafkaSinks, KafkaChannel) and model monitoring reach the TLS + SCRAM broker as their own
least-privilege users, with ACLs on exactly the topics and groups each uses (threat model T15)."""

import re

import yaml

from test_irsa_and_kafka_security import ROOT, _build, prod_rendered  # noqa: F401  (fixture)

EKS = ROOT / "platform/targets/eks-oss"

ACLS = EKS / "components/kafka-client-users/apply-acls.sh"
ENDPOINTS = (ROOT / "platform/config/endpoints/endpoints.env").read_text()
BOOTSTRAP = re.search(r"^KAFKA_BOOTSTRAP_SERVERS=(.+)$", ENDPOINTS, re.M).group(1)
TOPICS = dict(
    line.split("=", 1)
    for line in (ROOT / "contracts/topics/topics.env").read_text().splitlines()
    if re.match(r"^TOPIC_\w+=", line)
)


def _one(docs, kind, name):
    return next(d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name)


def _acl_calls():
    """(user variable, operations, flags) of every `allow` call in the script."""
    calls = []
    for line in ACLS.read_text().splitlines():
        m = re.match(r'\s+allow "\$(\w+)" (\S+) (.+)$', line)
        if m:
            calls.append((m.group(1), m.group(2).split(","), m.group(3)))
    return calls


def test_acl_script_grants_nothing_wide():
    calls = _acl_calls()
    assert {u for u, _, _ in calls} == {
        "SCORING_USER",
        "CHANNEL_USER",
        "MONITORING_USER",
    }
    text = ACLS.read_text()
    assert not re.search(r"User:\*|--(topic|group) ['\"]?\*", text)
    for user, ops, flags in calls:
        assert (
            "All" not in ops
            and "--cluster" not in flags
            and "'*'" not in flags
            and '"*"' not in flags
        ), (user, ops, flags)
        # a resource is a variable from shared-topics, a literal group, or a prefix of one client
        assert re.search(r"--(topic|group) (\"\$TOPIC_\w+\"|[\w.-]+)", flags), flags
    for var in re.findall(r"\$\{?(TOPIC_\w+)", text):
        assert f"{var}" in TOPICS, var
    assert (
        'echo "$' not in text and 'PASSWORD"' in text
    )  # the password is only an argument, never echoed


def test_acl_scopes_match_what_each_client_uses():
    calls = {(u, tuple(o), f) for u, o, f in _acl_calls()}
    source = yaml.safe_load(
        (ROOT / "services/scoring/deploy/kafka-source.yaml").read_text()
    )
    group = source["spec"]["consumerGroup"]
    assert ("SCORING_USER", ("Read",), f"--group {group}") in calls
    assert (
        "SCORING_USER",
        ("Read", "Describe"),
        '--topic "$TOPIC_FEATURE_READY"',
    ) in calls
    for topic in ("TOPIC_SCORING", "TOPIC_SCORING_DLQ"):
        assert ("SCORING_USER", ("Write", "Describe"), f'--topic "${topic}"') in calls
    # the scoring user cannot read what it writes, nor write what it reads
    assert not any(
        u == "SCORING_USER" and "Read" in o and "TOPIC_SCORING" in f
        for u, o, f in calls
    )
    # monitoring only reads the scoring topic
    monitoring = [(o, f) for u, o, f in calls if u == "MONITORING_USER"]
    assert all("Write" not in o and "Create" not in o for o, _ in monitoring)
    assert (("Read", "Describe"), '--topic "$TOPIC_SCORING"') in monitoring
    # the channel user is confined to the namespace's channel topics and groups (prefixes)
    for user, _, flags in (c for c in _acl_calls() if c[0] == "CHANNEL_USER"):
        assert "--resource-pattern-type prefixed" in flags and re.search(
            r"--(topic|group) \S+\.kserve\.", flags
        )


def test_broker_enforces_acls_and_runs_the_acl_sidecar(prod_rendered):
    docs = _build(prod_rendered / "messaging/prod")
    sts = _one(docs, "StatefulSet", "kafka-broker")
    containers = {c["name"]: c for c in sts["spec"]["template"]["spec"]["containers"]}
    env = {e["name"]: e for e in containers["kafka"]["env"]}
    assert env["KAFKA_AUTHORIZER_CLASS_NAME"]["value"].endswith("StandardAuthorizer")
    assert env["KAFKA_ALLOW_EVERYONE_IF_NO_ACL_FOUND"]["value"] == "false"
    names = [e["name"] for e in containers["kafka"]["env"]]
    assert names.index("KAFKA_SHARED_USER") < names.index(
        "KAFKA_SUPER_USERS"
    )  # $(KAFKA_SHARED_USER) is expanded only if defined earlier
    supers = env["KAFKA_SUPER_USERS"]["value"]
    assert "*" not in supers and sorted(supers.split(";")) == [
        "User:$(KAFKA_SHARED_USER)",
        "User:ANONYMOUS",
    ]
    # the clients' listener is still the only advertised one, SASL_SSL
    assert env["KAFKA_LISTENER_SECURITY_PROTOCOL_MAP"]["value"].startswith(
        "CLIENT:SASL_SSL"
    )
    assert env["KAFKA_ADVERTISED_LISTENERS"]["value"].count("CLIENT://") == 1
    sidecar = containers["kafka-acls"]
    assert any(
        r.get("secretRef", {}).get("name") == "kafka-scram-users"
        for r in sidecar["envFrom"]
    )
    assert any(
        r.get("configMapRef", {}).get("name") == "shared-topics"
        for r in sidecar["envFrom"]
    )
    script = _one(docs, "ConfigMap", "kafka-acls-script")
    assert script["data"]["apply-acls.sh"] == ACLS.read_text()
    users = _one(docs, "ExternalSecret", "kafka-scram-users")
    assert {d["secretKey"] for d in users["spec"]["data"]} == {
        f"{c}_{k}"
        for c in ("SCORING", "CHANNEL", "MONITORING")
        for k in ("USER", "PASSWORD")
    }


def test_scoring_knative_resources_use_tls_scram_with_their_own_secret(prod_rendered):
    docs = _build(prod_rendered / "scoring/prod")
    source = _one(docs, "KafkaSource", "feature-ready-source")["spec"]
    assert source["bootstrapServers"] == [BOOTSTRAP]
    assert source["net"]["sasl"]["enable"] and source["net"]["tls"]["enable"]
    for ref in (
        source["net"]["sasl"]["type"],
        source["net"]["sasl"]["user"],
        source["net"]["sasl"]["password"],
        source["net"]["tls"]["caCert"],
    ):
        assert ref["secretKeyRef"]["name"] == "knative-kafka-auth"
    for name in ("scoring-output-sink", "scoring-dlq-sink"):
        sink = _one(docs, "KafkaSink", name)["spec"]
        assert (
            sink["bootstrapServers"] == [BOOTSTRAP]
            and sink["auth"]["secret"]["ref"]["name"] == "knative-kafka-auth"
        )
    es = _one(docs, "ExternalSecret", "knative-kafka-auth")
    assert es["metadata"]["namespace"] == "kserve"
    assert {d["secretKey"] for d in es["spec"]["data"]} == {
        "protocol",
        "sasl.mechanism",
        "user",
        "password",
        "ca.crt",
    }
    assert "PLAINTEXT" not in yaml.safe_dump(docs)


def test_monitoring_job_reads_the_scoring_topic_over_tls_scram_as_its_own_user(prod_rendered):
    docs = _build(prod_rendered / "monitoring/prod")
    cron = _one(docs, "CronJob", "model-monitoring")
    pod = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    container = pod["containers"][0]
    refs = {
        (r.get("configMapRef") or r.get("secretRef"))["name"]
        for r in container["envFrom"]
    }
    assert {"kafka-client-security", "kafka-client-credentials"} <= refs
    security = _one(docs, "ConfigMap", "kafka-client-security")
    assert security["metadata"]["namespace"] == "kserve"
    assert security["data"] == {
        "KAFKA_SECURITY_PROTOCOL": "SASL_SSL",
        "KAFKA_SASL_MECHANISM": "SCRAM-SHA-512",
        "KAFKA_SSL_CA_LOCATION": "/etc/kafka-ca/ca.crt",
    }
    volume = next(v for v in pod["volumes"] if v["name"] == "kafka-ca")
    assert (
        volume["secret"]["secretName"] == "kafka-ca-bundle"
        and "configMap" not in volume
    )
    assert any(
        m["name"] == "kafka-ca" and m["mountPath"] == "/etc/kafka-ca"
        for m in container["volumeMounts"]
    )
    user = _one(docs, "ExternalSecret", "kafka-client-credentials")["spec"]["data"]
    assert all(
        d["remoteRef"]["key"] == "crs/kserve/model-monitoring-kafka-credentials"
        for d in user
    )
    for name in ("kafka-client-credentials", "kafka-ca-bundle"):
        assert _one(docs, "ExternalSecret", name)["metadata"]["namespace"] == "kserve"


def test_each_client_has_its_own_secrets_manager_entry():
    users = yaml.safe_load(
        (EKS / "components/kafka-client-users/external-secret.yaml").read_text()
    )
    keys = {}
    for d in users["spec"]["data"]:
        keys.setdefault(d["secretKey"].split("_")[0], set()).add(d["remoteRef"]["key"])
    assert (
        all(len(v) == 1 for v in keys.values())
        and len({next(iter(v)) for v in keys.values()}) == 3
    )
    assert "crs/data-services/kafka-client-credentials" not in str(
        users
    )  # none of the three is the shared user


def test_knative_channel_config_points_at_the_secure_broker():
    docs = _build(EKS / "knative-channel-prod")
    config = _one(docs, "ConfigMap", "kafka-channel-config")
    assert config["data"]["bootstrap.servers"] == BOOTSTRAP
    secret_name = config["data"]["auth.secret.ref.name"]
    es = _one(docs, "ExternalSecret", secret_name)
    assert (
        es["metadata"]["namespace"]
        == config["metadata"]["namespace"]
        == "knative-eventing"
    )
    assert {d["secretKey"] for d in es["spec"]["data"]} == {
        "protocol",
        "sasl.mechanism",
        "user",
        "password",
        "ca.crt",
    }
