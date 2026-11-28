"""Kafka client security settings, read from the environment, shared by every Kafka client.

Default is PLAINTEXT and the functions return nothing extra, so a client built from them behaves exactly as
before. Settings (all optional):

    KAFKA_SECURITY_PROTOCOL  PLAINTEXT (default), SSL, SASL_PLAINTEXT or SASL_SSL
    KAFKA_SASL_MECHANISM     SCRAM-SHA-512 (default when the protocol uses SASL) or SCRAM-SHA-256
    KAFKA_SASL_USERNAME      from a Secret
    KAFKA_SASL_PASSWORD      from a Secret
    KAFKA_SSL_CA_LOCATION    path of the CA bundle (PEM) that signed the broker certificate; unset = system store

Three renderings of the same settings: ``kafka_client_config`` (confluent_kafka / librdkafka keys),
``kafka_python_config`` (kafka-python keyword arguments) and ``flink_kafka_properties`` (Flink SQL
``properties.*`` lines). A copy of this file sits next to the Feast repo and the Flink jobs, because those
images are built from their own folder; tests/unit/infra/test_transport_security.py fails if the copies differ.
"""

import os
from typing import Mapping, Optional

PROTOCOLS = ("PLAINTEXT", "SSL", "SASL_PLAINTEXT", "SASL_SSL")
MECHANISMS = ("SCRAM-SHA-512", "SCRAM-SHA-256")
_SCRAM_LOGIN_MODULE = "org.apache.kafka.common.security.scram.ScramLoginModule"


class _Settings:
    def __init__(self, env: Mapping[str, str]):
        self.protocol = (env.get("KAFKA_SECURITY_PROTOCOL") or "PLAINTEXT").upper()
        if self.protocol not in PROTOCOLS:
            raise ValueError(f"KAFKA_SECURITY_PROTOCOL={self.protocol!r} is not allowed; use one of {', '.join(PROTOCOLS)}")
        self.sasl = self.protocol.startswith("SASL")
        self.tls = self.protocol.endswith("SSL")
        self.mechanism = (env.get("KAFKA_SASL_MECHANISM") or "SCRAM-SHA-512").upper()
        self.username = env.get("KAFKA_SASL_USERNAME") or ""
        self.password = env.get("KAFKA_SASL_PASSWORD") or ""
        self.ca_location = env.get("KAFKA_SSL_CA_LOCATION") or ""
        if self.sasl:
            if self.mechanism not in MECHANISMS:
                raise ValueError(
                    f"KAFKA_SASL_MECHANISM={self.mechanism!r} is not allowed; use one of {', '.join(MECHANISMS)}"
                )
            if not self.username or not self.password:
                raise ValueError(f"KAFKA_SECURITY_PROTOCOL={self.protocol} needs KAFKA_SASL_USERNAME and KAFKA_SASL_PASSWORD")


def _settings(env: Optional[Mapping[str, str]]) -> _Settings:
    return _Settings(os.environ if env is None else env)


def kafka_client_config(env: Optional[Mapping[str, str]] = None) -> dict:
    """Extra keys to merge into a confluent_kafka Consumer, Producer or AdminClient config."""
    s = _settings(env)
    if s.protocol == "PLAINTEXT":
        return {}
    cfg = {"security.protocol": s.protocol}
    if s.sasl:
        cfg.update({"sasl.mechanism": s.mechanism, "sasl.username": s.username, "sasl.password": s.password})
    if s.tls and s.ca_location:
        cfg["ssl.ca.location"] = s.ca_location
    return cfg


def kafka_python_config(env: Optional[Mapping[str, str]] = None) -> dict:
    """Extra keyword arguments for kafka-python's KafkaConsumer, KafkaProducer or KafkaAdminClient."""
    s = _settings(env)
    if s.protocol == "PLAINTEXT":
        return {}
    cfg = {"security_protocol": s.protocol}
    if s.sasl:
        cfg.update({"sasl_mechanism": s.mechanism, "sasl_plain_username": s.username, "sasl_plain_password": s.password})
    if s.tls and s.ca_location:
        cfg["ssl_cafile"] = s.ca_location
    return cfg


def _sql_literal(value: str) -> str:
    return value.replace("'", "''")


def flink_kafka_properties(env: Optional[Mapping[str, str]] = None, indent: str = " " * 12) -> str:
    """Flink SQL ``'properties.*' = '...',`` lines (each ends with a comma) to place inside a Kafka WITH clause.

    Empty for PLAINTEXT. A PEM CA is passed as a PEM truststore, which the Kafka client in Flink 1.17 reads.
    """
    s = _settings(env)
    if s.protocol == "PLAINTEXT":
        return ""
    props = {"properties.security.protocol": s.protocol}
    if s.sasl:
        jaas_user = s.username.replace("\\", "\\\\").replace('"', '\\"')
        jaas_pass = s.password.replace("\\", "\\\\").replace('"', '\\"')
        props["properties.sasl.mechanism"] = s.mechanism
        props["properties.sasl.jaas.config"] = f'{_SCRAM_LOGIN_MODULE} required username="{jaas_user}" password="{jaas_pass}";'
    if s.tls and s.ca_location:
        props["properties.ssl.truststore.type"] = "PEM"
        props["properties.ssl.truststore.location"] = s.ca_location
    return "".join(f"{indent}'{k}' = '{_sql_literal(v)}',\n" for k, v in props.items())
