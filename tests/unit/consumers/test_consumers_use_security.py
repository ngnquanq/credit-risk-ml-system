"""The consumers and the recorder pass the security settings to both the consumer and the producer."""

from unittest.mock import patch

import pytest

SASL = {
    "KAFKA_SECURITY_PROTOCOL": "SASL_SSL",
    "KAFKA_SASL_USERNAME": "svc",
    "KAFKA_SASL_PASSWORD": "pw",
}


@pytest.mark.parametrize("module,cls", [("entrypoints.bureau_consumer", "ExternalBureauService"), ("entrypoints.feature_consumer", None)])
def test_consumer_and_producer_carry_security(monkeypatch, module, cls):
    import importlib

    mod = importlib.import_module(module)
    cls = cls or next(n for n in dir(mod) if n.endswith("Service") and n != "TransientLookupFailure" and isinstance(getattr(mod, n), type))
    for k, v in SASL.items():
        monkeypatch.setenv(k, v)
    with patch.object(mod, "Consumer") as consumer, patch.object(mod, "Producer") as producer:
        getattr(mod, cls)()
    for built in (consumer, producer):
        assert built.call_args.args[0]["security.protocol"] == "SASL_SSL"
        assert built.call_args.args[0]["sasl.username"] == "svc"


def test_consumer_defaults_stay_plaintext(monkeypatch):
    import entrypoints.bureau_consumer as mod

    for k in SASL:
        monkeypatch.delenv(k, raising=False)
    with patch.object(mod, "Consumer") as consumer, patch.object(mod, "Producer") as producer:
        mod.ExternalBureauService()
    assert "security.protocol" not in consumer.call_args.args[0]
    assert producer.call_args.args[0] == {"bootstrap.servers": mod.os.getenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092"), "acks": "all"}
