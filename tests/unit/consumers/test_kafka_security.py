"""Kafka client security from the environment: default PLAINTEXT changes nothing; SASL/SCRAM over TLS fills every client."""

import pytest

from transport_security.kafka_security import flink_kafka_properties, kafka_client_config, kafka_python_config

SASL_SSL = {
    "KAFKA_SECURITY_PROTOCOL": "SASL_SSL",
    "KAFKA_SASL_USERNAME": "svc",
    "KAFKA_SASL_PASSWORD": "pw",
    "KAFKA_SSL_CA_LOCATION": "/etc/kafka-ca/ca.crt",
}


@pytest.mark.parametrize("env", [{}, {"KAFKA_SECURITY_PROTOCOL": ""}, {"KAFKA_SECURITY_PROTOCOL": "plaintext"}])
def test_default_is_plaintext_and_adds_nothing(env):
    assert kafka_client_config(env) == {}
    assert kafka_python_config(env) == {}
    assert flink_kafka_properties(env) == ""


def test_confluent_config_for_scram_over_tls():
    assert kafka_client_config(SASL_SSL) == {
        "security.protocol": "SASL_SSL",
        "sasl.mechanism": "SCRAM-SHA-512",
        "sasl.username": "svc",
        "sasl.password": "pw",
        "ssl.ca.location": "/etc/kafka-ca/ca.crt",
    }


def test_kafka_python_config_for_scram_over_tls():
    assert kafka_python_config(SASL_SSL) == {
        "security_protocol": "SASL_SSL",
        "sasl_mechanism": "SCRAM-SHA-512",
        "sasl_plain_username": "svc",
        "sasl_plain_password": "pw",
        "ssl_cafile": "/etc/kafka-ca/ca.crt",
    }


def test_flink_properties_use_a_scram_jaas_line_and_a_pem_truststore():
    text = flink_kafka_properties(SASL_SSL)
    assert "'properties.security.protocol' = 'SASL_SSL'," in text
    assert "'properties.sasl.mechanism' = 'SCRAM-SHA-512'," in text
    assert 'ScramLoginModule required username="svc" password="pw";' in text
    assert "'properties.ssl.truststore.type' = 'PEM'," in text
    assert "'properties.ssl.truststore.location' = '/etc/kafka-ca/ca.crt'," in text
    assert all(line.rstrip().endswith(",") for line in text.splitlines())


def test_flink_properties_escape_quotes_in_the_password():
    text = flink_kafka_properties({**SASL_SSL, "KAFKA_SASL_PASSWORD": "a'b\"c"})
    assert "password=\"a''b\\\"c\"" in text


def test_tls_without_sasl_has_no_credentials():
    env = {"KAFKA_SECURITY_PROTOCOL": "SSL"}
    assert kafka_client_config(env) == {"security.protocol": "SSL"}


def test_sasl_without_credentials_fails_fast():
    with pytest.raises(ValueError, match="KAFKA_SASL_USERNAME"):
        kafka_client_config({"KAFKA_SECURITY_PROTOCOL": "SASL_SSL"})


def test_unknown_protocol_and_mechanism_fail_fast():
    with pytest.raises(ValueError, match="KAFKA_SECURITY_PROTOCOL"):
        kafka_client_config({"KAFKA_SECURITY_PROTOCOL": "TLS"})
    with pytest.raises(ValueError, match="KAFKA_SASL_MECHANISM"):
        kafka_client_config({**SASL_SSL, "KAFKA_SASL_MECHANISM": "PLAIN"})


def test_environment_is_read_when_no_mapping_is_passed(monkeypatch):
    for k, v in SASL_SSL.items():
        monkeypatch.setenv(k, v)
    assert kafka_client_config()["sasl.username"] == "svc"
