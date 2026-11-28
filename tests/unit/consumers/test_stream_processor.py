"""Tests for FeastStreamProcessor."""

import importlib
import sys
import types
from unittest.mock import MagicMock, patch

import pytest


def _install_optional_runtime_stubs():
    """Provide lightweight stubs for optional services not installed in unit tests."""
    if "feast" not in sys.modules:
        feast_stub = types.ModuleType("feast")
        feast_stub.FeatureStore = MagicMock()
        sys.modules["feast"] = feast_stub

    if "kafka" not in sys.modules:
        kafka_stub = types.ModuleType("kafka")
        kafka_stub.KafkaConsumer = MagicMock()
        kafka_stub.KafkaProducer = MagicMock()
        sys.modules["kafka"] = kafka_stub

    if "redis" not in sys.modules:
        redis_stub = types.ModuleType("redis")
        redis_stub.Redis = MagicMock()
        sys.modules["redis"] = redis_stub


def _processor_module():
    _install_optional_runtime_stubs()
    return importlib.import_module("feast_repo.stream_processor")


def _build_processor():
    """Build FeastStreamProcessor with all infra mocked out."""
    stream_processor = _processor_module()
    with patch.object(stream_processor, "FeatureStore") as MockFS, \
         patch.object(stream_processor, "KafkaProducer") as MockKP, \
         patch.object(stream_processor.redis, "Redis") as MockRedis, \
         patch.object(stream_processor.ReadinessCoordinator, "from_env") as MockReadiness:
        mock_fs = MagicMock()
        MockFS.return_value = mock_fs
        mock_producer = MagicMock()
        MockKP.return_value = mock_producer
        mock_redis = MagicMock()
        mock_redis.ping.return_value = True
        MockRedis.return_value = mock_redis
        MockReadiness.return_value = MagicMock()

        proc = stream_processor.FeastStreamProcessor(repo_path="/tmp/fake")
        proc._mock_fs = mock_fs
        proc._mock_producer = mock_producer
        proc._mock_redis = mock_redis
        return proc


def stream_status():
    return _processor_module().ReadinessStatus


class TestExtractSkIdCurrAndFeatures:
    @pytest.fixture(autouse=True)
    def processor(self):
        self.proc = _build_processor()

    def test_plain_message(self):
        sk, feats = self.proc.extract_sk_id_curr_and_features(
            {"sk_id_curr": "100", "feat_a": 1.0, "feat_b": 2.0}
        )
        assert sk == "100"
        assert feats == {"feat_a": 1.0, "feat_b": 2.0}

    def test_debezium_envelope(self):
        msg = {"payload": {"after": {"sk_id_curr": "200", "x": 5}}}
        sk, feats = self.proc.extract_sk_id_curr_and_features(msg)
        assert sk == "200"
        assert feats == {"x": 5}

    def test_no_sk_id_returns_none(self):
        sk, feats = self.proc.extract_sk_id_curr_and_features({"other": 1})
        assert sk is None
        assert feats == {}

    def test_sk_id_excluded_from_features(self):
        sk, feats = self.proc.extract_sk_id_curr_and_features({"sk_id_curr": "1", "a": 1})
        assert "sk_id_curr" not in feats


class TestQueueFeaturesForBatch:
    @pytest.fixture(autouse=True)
    def processor(self):
        self.proc = _build_processor()

    def test_queues_to_correct_buffer(self):
        self.proc.queue_features_for_batch("100", "application", {"a": 1})
        assert not self.proc.batch_buffers["application"].empty()
        assert self.proc.batch_buffers["external"].empty()

    def test_empty_features_not_queued(self):
        self.proc.queue_features_for_batch("100", "application", {})
        assert self.proc.batch_buffers["application"].empty()


class TestFlushBatchToRedis:
    @pytest.fixture(autouse=True)
    def processor(self):
        self.proc = _build_processor()

    def test_writes_batch_to_feast(self):
        batch = [{"sk_id_curr": "100", "features": {"feat_a": 1.0}}]
        self.proc.readiness.register_arrival.return_value = stream_status().PENDING

        with patch.object(self.proc, "_expected_fields_for_source", return_value=["feat_a"]):
            self.proc._flush_batch_to_redis(batch, "application")

        self.proc._mock_fs.write_to_online_store.assert_called_once()
        call_kwargs = self.proc._mock_fs.write_to_online_store.call_args
        assert call_kwargs.kwargs["feature_view_name"] == "application_features"

    def test_publishes_only_on_ready_first_time(self):
        batch = [{"sk_id_curr": str(i), "features": {"feat_a": 1.0}} for i in range(3)]
        R = stream_status()
        self.proc.readiness.register_arrival.side_effect = [R.PENDING, R.READY_FIRST_TIME, R.ALREADY_READY]

        with patch.object(self.proc, "_expected_fields_for_source", return_value=["feat_a"]), \
             patch.object(self.proc, "publish_feature_ready_event") as mock_pub:
            self.proc._flush_batch_to_redis(batch, "external")
            mock_pub.assert_called_once_with("1")

    def test_feast_write_failure_does_not_crash(self):
        batch = [{"sk_id_curr": "100", "features": {"feat_a": 1.0}}]
        self.proc._mock_fs.write_to_online_store.side_effect = Exception("Redis full")

        with patch.object(self.proc, "_expected_fields_for_source", return_value=["feat_a"]):
            self.proc._flush_batch_to_redis(batch, "application")


class TestPublishFeatureReadyEvent:
    @pytest.fixture(autouse=True)
    def processor(self):
        self.proc = _build_processor()

    def test_producer_failure_logged_not_raised(self):
        self.proc._mock_producer.send.side_effect = Exception("Kafka down")
        assert self.proc.publish_feature_ready_event("100") is False
        self.proc.readiness.confirm_ready.assert_not_called()  # marker stays in-flight, sweeper republishes

    def test_event_carries_ready_at_and_no_source(self):
        self.proc.publish_feature_ready_event("100")
        _, kwargs = self.proc._mock_producer.send.call_args
        assert kwargs["key"] == "100"
        assert set(kwargs["value"]) == {"sk_id_curr", "ready_at"}

    def test_delivery_confirmation_moves_marker_to_dispatched(self):
        future = MagicMock()
        self.proc._mock_producer.send.return_value = future
        self.proc.publish_feature_ready_event("100")
        future.add_callback.call_args.args[0](MagicMock())
        self.proc.readiness.confirm_ready.assert_called_once_with("100")

    def test_timeout_event_and_confirmation(self):
        future = MagicMock()
        self.proc._mock_producer.send.return_value = future
        self.proc.publish_feature_timeout_event("100", ("dwh",), 12.5)
        args, kwargs = self.proc._mock_producer.send.call_args
        assert args[0] == "hc.feature_timeout"
        assert kwargs["value"] == {"sk_id_curr": "100", "missing_groups": ["dwh"], "first_seen_ts": 12.5}
        future.add_callback.call_args.args[0](MagicMock())
        self.proc.readiness.confirm_timeout.assert_called_once_with("100")


class TestReadinessSweep:
    @pytest.fixture(autouse=True)
    def processor(self):
        self.proc = _build_processor()

    def test_sweep_publishes_timeouts_and_republishes_stuck_ready(self):
        from feast_repo.readiness import Incomplete, SweepResult, TimedOut
        self.proc.readiness.sweep.return_value = SweepResult(
            soft=[Incomplete("1", ("dwh",), 1.0)],
            timed_out=[TimedOut("2", ("external",), 2.0)],
            ready_republish=["3"],
        )
        with patch.object(self.proc, "publish_feature_timeout_event") as timeout, \
             patch.object(self.proc, "publish_feature_ready_event") as ready:
            self.proc.run_readiness_sweep()
        timeout.assert_called_once_with("2", ("external",), 2.0)  # soft one publishes nothing
        ready.assert_called_once_with("3")


class TestTransportSecurity:
    def test_kafka_and_redis_options_come_from_the_environment(self, monkeypatch):
        for k, v in {
            "KAFKA_SECURITY_PROTOCOL": "SASL_SSL",
            "KAFKA_SASL_USERNAME": "svc",
            "KAFKA_SASL_PASSWORD": "pw",
            "FEAST_REDIS_SSL": "true",
            "FEAST_REDIS_PASSWORD": "rpw",
        }.items():
            monkeypatch.setenv(k, v)
        stream_processor = _processor_module()
        with patch.object(stream_processor, "FeatureStore"), \
             patch.object(stream_processor, "KafkaProducer") as MockKP, \
             patch.object(stream_processor.redis, "Redis") as MockRedis, \
             patch.object(stream_processor.ReadinessCoordinator, "from_env"):
            stream_processor.FeastStreamProcessor(repo_path="/tmp/fake")
        assert MockKP.call_args.kwargs["security_protocol"] == "SASL_SSL"
        assert MockKP.call_args.kwargs["sasl_plain_username"] == "svc"
        assert MockRedis.call_args.kwargs["ssl"] is True
        assert MockRedis.call_args.kwargs["password"] == "rpw"

    def test_defaults_pass_no_security_arguments(self, monkeypatch):
        for k in ("KAFKA_SECURITY_PROTOCOL", "FEAST_REDIS_SSL", "FEAST_REDIS_PASSWORD"):
            monkeypatch.delenv(k, raising=False)
        stream_processor = _processor_module()
        with patch.object(stream_processor, "FeatureStore"), \
             patch.object(stream_processor, "KafkaProducer") as MockKP, \
             patch.object(stream_processor.redis, "Redis") as MockRedis, \
             patch.object(stream_processor.ReadinessCoordinator, "from_env"):
            stream_processor.FeastStreamProcessor(repo_path="/tmp/fake")
        assert "security_protocol" not in MockKP.call_args.kwargs
        assert "ssl" not in MockRedis.call_args.kwargs and "password" not in MockRedis.call_args.kwargs
