"""Tests for FeastStreamProcessor."""

from collections import namedtuple
import importlib
import sys
import types
from types import SimpleNamespace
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

    if "kafka.structs" not in sys.modules and not hasattr(sys.modules["kafka"], "__path__"):
        structs_stub = types.ModuleType("kafka.structs")
        structs_stub.TopicPartition = namedtuple("TopicPartition", "topic partition")
        structs_stub.OffsetAndMetadata = namedtuple("OffsetAndMetadata", "offset metadata leader_epoch")
        sys.modules["kafka.structs"] = structs_stub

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


class TestProcessKafkaBatch:
    @pytest.fixture(autouse=True)
    def processor(self):
        self.proc = _build_processor()

    def test_materializes_batch_and_returns_only_polled_offsets(self):
        from kafka.structs import OffsetAndMetadata, TopicPartition

        records = [
            SimpleNamespace(
                topic="features", partition=2, offset=10,
                value={"sk_id_curr": "100", "feat_a": 1.0},
            ),
            SimpleNamespace(
                topic="features", partition=2, offset=11,
                value={"other": "intentional skip"},
            ),
            SimpleNamespace(topic="features", partition=2, offset=12, value=b"not-json"),
        ]
        with patch.object(self.proc, "_flush_batch_to_redis") as flush:
            offsets = self.proc.process_kafka_batch(records, "application")

        flush.assert_called_once_with(
            [{"sk_id_curr": "100", "features": {"feat_a": 1.0}}], "application"
        )
        assert offsets == {TopicPartition("features", 2): OffsetAndMetadata(13, "", -1)}

    def test_failed_materialization_does_not_return_offsets_to_commit(self):
        record = SimpleNamespace(
            topic="features", partition=0, offset=4,
            value={"sk_id_curr": "100", "feat_a": 1.0},
        )
        with patch.object(self.proc, "_flush_batch_to_redis", side_effect=RuntimeError("Redis down")):
            with pytest.raises(RuntimeError, match="Redis down"):
                self.proc.process_kafka_batch([record], "application")

    def test_consumer_commits_explicit_offsets_after_batch_succeeds(self):
        stream_processor = _processor_module()
        record = SimpleNamespace(
            topic="features", partition=0, offset=4,
            value={"sk_id_curr": "100", "feat_a": 1.0},
        )

        class Consumer:
            commits = []
            polls = 0

            def partitions_for_topic(self, topic):
                return {0}

            def poll(self, **kwargs):
                self.polls += 1
                if self.polls == 1:
                    assert kwargs["max_records"] == self.proc.batch_size
                    return {"partition": [record]}
                raise KeyboardInterrupt

            def commit(self, **kwargs):
                self.commits.append(kwargs["offsets"])

            def close(self):
                pass

        consumer = Consumer()
        consumer.proc = self.proc
        with patch.object(stream_processor, "KafkaConsumer", return_value=consumer) as mock_consumer, \
             patch.object(self.proc, "_flush_batch_to_redis") as flush:
            with pytest.raises(KeyboardInterrupt):
                self.proc.run_consumer_thread("features", "application")

        flush.assert_called_once()
        assert mock_consumer.call_args.kwargs["enable_auto_commit"] is False
        assert mock_consumer.call_args.kwargs["max_poll_records"] == self.proc.batch_size
        assert len(consumer.commits) == 1
        offsets = consumer.commits[0]
        assert next(iter(offsets.values())).offset == 5

    def test_consumer_does_not_commit_after_materialization_failure(self):
        stream_processor = _processor_module()
        record = SimpleNamespace(
            topic="features", partition=0, offset=4,
            value={"sk_id_curr": "100", "feat_a": 1.0},
        )

        class Consumer:
            commits = []
            polls = 0

            def partitions_for_topic(self, topic):
                return {0}

            def poll(self, **kwargs):
                self.polls += 1
                if self.polls == 1:
                    return {"partition": [record]}
                raise KeyboardInterrupt

            def commit(self, **kwargs):
                self.commits.append(kwargs["offsets"])

            def close(self):
                pass

        consumer = Consumer()
        with patch.object(stream_processor, "KafkaConsumer", return_value=consumer), \
             patch.object(self.proc, "_flush_batch_to_redis", side_effect=RuntimeError("Redis down")), \
             patch.object(stream_processor.time, "sleep", side_effect=KeyboardInterrupt):
            with pytest.raises(KeyboardInterrupt):
                self.proc.run_consumer_thread("features", "application")

        assert consumer.commits == []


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

    def test_feast_write_failure_propagates_for_kafka_retry(self):
        batch = [{"sk_id_curr": "100", "features": {"feat_a": 1.0}}]
        self.proc._mock_fs.write_to_online_store.side_effect = Exception("Redis full")

        with patch.object(self.proc, "_expected_fields_for_source", return_value=["feat_a"]):
            with pytest.raises(Exception, match="Redis full"):
                self.proc._flush_batch_to_redis(batch, "application")

    def test_coordination_failure_propagates_for_kafka_retry(self):
        batch = [{"sk_id_curr": "100", "features": {"feat_a": 1.0}}]
        self.proc.readiness.register_arrival.side_effect = RuntimeError("Redis coordination down")

        with patch.object(self.proc, "_expected_fields_for_source", return_value=["feat_a"]):
            with pytest.raises(RuntimeError, match="Redis coordination down"):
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


@pytest.mark.parametrize("failure", ["registry", "online store", "stopped consumer"])
def test_deployed_stream_command_initializes_tracing_and_fails_unhealthy_workers(failure, monkeypatch, tmp_path):
    import runpy
    from pathlib import Path

    module = _processor_module()
    processor = _build_processor()
    processor._mock_fs.list_stream_feature_views.return_value = [
        SimpleNamespace(name=name) for name in processor.feature_view_map.values()
    ]
    if failure == "registry":
        processor._mock_fs.refresh_registry.side_effect = RuntimeError("registry")
    if failure == "online store":
        processor._mock_fs.get_online_features.side_effect = RuntimeError("online store")
    monkeypatch.setattr(module, "FeastStreamProcessor", lambda **kwargs: processor)
    tracing = MagicMock()
    monkeypatch.setattr(module, "configure_tracing", tracing)
    monkeypatch.setattr(module.os, "chdir", lambda _: None)
    monkeypatch.setattr(module, "LIVENESS_FILE", tmp_path / "live")
    monkeypatch.setattr(module, "READINESS_FILE", tmp_path / "ready")
    monkeypatch.setitem(sys.modules, "stream_processor", module)
    for name, attrs in (
        ("entities", ("customer",)),
        ("feature_views", ("fv_application_features", "fv_external", "fv_dwh")),
        ("feature_services", ("realtime_scoring_v1",)),
    ):
        dependency = types.ModuleType(name)
        for attr in attrs:
            setattr(dependency, attr, object())
        monkeypatch.setitem(sys.modules, name, dependency)
    monkeypatch.setattr(module.threading, "Thread", lambda **_: SimpleNamespace(start=lambda: None, is_alive=lambda: False))

    repository = Path(module.__file__).with_name("repository.py")
    monkeypatch.setattr(sys, "argv", [str(repository), "stream"])
    reason = "stopped making progress" if failure == "stopped consumer" else failure
    with pytest.raises(RuntimeError, match=reason):
        runpy.run_path(str(repository), run_name="__main__")
    tracing.assert_called_once()
    assert not (tmp_path / "live").exists() and not (tmp_path / "ready").exists()


def test_consumer_progress_controls_readiness_and_liveness(monkeypatch, tmp_path):
    module = _processor_module()
    processor = _build_processor()
    monkeypatch.setattr(module, "LIVENESS_FILE", tmp_path / "live")
    monkeypatch.setattr(module, "READINESS_FILE", tmp_path / "ready")
    live_thread = SimpleNamespace(is_alive=lambda: True)
    threads = {"application": live_thread}
    processor.consumer_progress["application"] = module.time.monotonic()
    processor.update_health(threads)
    assert (tmp_path / "live").exists() and not (tmp_path / "ready").exists()
    processor.ready_consumers.add("application")
    processor.update_health(threads)
    assert (tmp_path / "ready").exists()
    processor.consumer_progress["application"] -= module.PROGRESS_TIMEOUT_S + 1
    with pytest.raises(RuntimeError, match="stopped making progress"):
        processor.update_health(threads)


def test_stream_processor_and_feature_views_read_the_same_input_topics():
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[3] / "services/feature-store/feast_repo"
    pattern = re.compile(r'os\.getenv\("(FEAST_TOPIC_(?:APP_FEATURES|EXTERNAL|DWH))", "([^"]+)"\)')
    views = dict(pattern.findall((root / "feature_views.py").read_text()))
    processor = dict(pattern.findall((root / "stream_processor.py").read_text()))
    assert set(views) == {"FEAST_TOPIC_APP_FEATURES", "FEAST_TOPIC_EXTERNAL", "FEAST_TOPIC_DWH"}
    assert views == processor
