"""Durable Flink checkpoints on MinIO: job options, the restore lookup, and the rendered overlay (ADR-0007)."""

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "services/stream-features/flink/jobs"))

from checkpointing import apply_checkpointing, checkpoint_options  # noqa: E402
OVERLAY = ROOT / "services/stream-features/overlays/checkpoints-minio"
JOBS = ROOT / "services/stream-features/flink/jobs"

spec = importlib.util.spec_from_file_location("latest_checkpoint", OVERLAY / "latest_checkpoint.py")
latest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(latest)


class FakeConfig:
    def __init__(self):
        self.values = {}

    def set_string(self, key, value):
        self.values[key] = value


class FakeEnv:
    def __init__(self):
        self.config = FakeConfig()

    def get_config(self):
        return self

    def get_configuration(self):
        return self.config


def test_no_directory_means_no_change():
    env = FakeEnv()
    assert apply_checkpointing(env, "cdc-application-etl", {}) == {} and env.config.values == {}


def test_options_are_exactly_once_retained_and_per_job():
    options = checkpoint_options("cdc-application-etl", {"FLINK_CHECKPOINT_DIR": "s3://flink-state/checkpoints/"})
    assert options["execution.checkpointing.mode"] == "EXACTLY_ONCE"
    assert options["execution.checkpointing.externalized-checkpoint-retention"] == "RETAIN_ON_CANCELLATION"
    assert options["state.checkpoints.dir"] == "s3://flink-state/checkpoints/cdc-application-etl"
    assert options["execution.checkpointing.interval"] == "60s"
    env = FakeEnv()
    apply_checkpointing(env, "bureau-aggregation-etl", {"FLINK_CHECKPOINT_DIR": "s3://b/c", "FLINK_CHECKPOINT_INTERVAL": "30s"})
    assert env.config.values["state.checkpoints.dir"] == "s3://b/c/bureau-aggregation-etl"
    assert env.config.values["execution.checkpointing.interval"] == "30s"


def test_job_name_cannot_escape_the_prefix():
    with pytest.raises(ValueError):
        checkpoint_options("../x", {"FLINK_CHECKPOINT_DIR": "s3://b/c"})


def test_both_jobs_call_apply_checkpointing_with_their_own_name():
    assert 'apply_checkpointing(t_env, "cdc-application-etl")' in (JOBS / "cdc_application_etl.py").read_text()
    assert 'apply_checkpointing(t_env, "bureau-aggregation-etl")' in (JOBS / "bureau_aggregation_etl.py").read_text()


def test_sigv4_matches_the_published_aws_example():
    empty = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    header = latest.sign("GET", "examplebucket.s3.amazonaws.com", "/test.txt", "",
                         {"host": "examplebucket.s3.amazonaws.com", "range": "bytes=0-9", "x-amz-content-sha256": empty,
                          "x-amz-date": "20130524T000000Z"},
                         empty, "us-east-1", "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",  # gitleaks:allow
                         "20130524T000000Z")
    assert header.endswith("Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41")


def test_newest_checkpoint_skips_unfinished_ones_and_picks_the_latest_write():
    entries = [
        ("checkpoints/j/aaa/chk-3/_metadata", "2026-12-03T10:00:00.000Z"),
        ("checkpoints/j/aaa/chk-4/_metadata", "2026-12-03T10:01:00.000Z"),
        ("checkpoints/j/aaa/chk-5/abc-state-file", "2026-12-03T10:02:00.000Z"),  # chk-5 has no _metadata yet
        ("checkpoints/j/bbb/chk-1/_metadata", "2026-12-03T09:00:00.000Z"),
    ]
    assert latest.newest(entries) == "checkpoints/j/aaa/chk-4"
    assert latest.newest([]) == ""
    assert latest.newest([("checkpoints/j/aaa/chk-5/x", "2026-12-03T10:02:00.000Z")]) == ""


def test_listing_parser_reads_keys_and_the_continuation_token():
    xml = ('<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><IsTruncated>true</IsTruncated>'
           "<NextContinuationToken>t1</NextContinuationToken><Contents><Key>a/chk-1/_metadata</Key>"
           "<LastModified>2026-12-03T10:00:00.000Z</LastModified></Contents></ListBucketResult>")
    entries, token = latest.parse_listing(xml)
    assert entries == [("a/chk-1/_metadata", "2026-12-03T10:00:00.000Z")] and token == "t1"


def test_main_prints_the_s3_path(monkeypatch, capsys):
    monkeypatch.setattr(latest, "_list", lambda *a, **k: iter([("checkpoints/cdc-application-etl/j1/chk-7/_metadata", "2026-12-03T10:00:00.000Z")]))
    env = {"FLINK_CHECKPOINT_DIR": "s3://flink-state/checkpoints", "FLINK_STATE_ENDPOINT": "http://x:9000",
           "AWS_ACCESS_KEY_ID": "k", "AWS_SECRET_ACCESS_KEY": "s"}
    assert latest.main(["x", "cdc-application-etl"], env) == 0
    assert capsys.readouterr().out.strip() == "s3://flink-state/checkpoints/cdc-application-etl/j1/chk-7"


@pytest.fixture(scope="module")
def rendered():
    if shutil.which("kubectl") is None:
        pytest.skip("CRS_TOOL_MISSING kubectl")
    out = subprocess.run(["kubectl", "kustomize", str(OVERLAY)], check=True, capture_output=True, text=True).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def _by(docs, kind, name):
    return next(d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name)


def test_overlay_checkpoints_to_the_in_cluster_minio_with_the_s3_plugin(rendered):
    base = (ROOT / "services/stream-features/deploy/01-flink.yaml").read_text()
    for name in ("flink-jobmanager", "flink-taskmanager"):
        container = _by(rendered, "Deployment", name)["spec"]["template"]["spec"]["containers"][0]
        env = {e["name"]: e for e in container["env"]}
        assert env["ENABLE_BUILT_IN_PLUGINS"]["value"].startswith("flink-s3-fs-hadoop")
        props = env["FLINK_PROPERTIES"]["value"]
        assert "state.checkpoints.dir: s3://flink-state/checkpoints" in props
        assert "execution.checkpointing.mode: EXACTLY_ONCE" in props
        assert "RETAIN_ON_CANCELLATION" in props and "s3.path.style.access: true" in props
        assert "flink-state-minio.data-services.svc.cluster.local:9000" in props
        assert "s3.access-key" not in props and "s3.secret-key" not in props  # keys come from the Secret, not the property text
        assert env["AWS_ACCESS_KEY_ID"]["valueFrom"]["secretKeyRef"]["name"] == "flink-state-credentials"
        for line in props.splitlines():
            if line.startswith(("jobmanager.rpc", "blob.", "akka.", "python.", "taskmanager.")):
                assert line.strip() in base, line


def test_submit_jobs_restore_from_the_latest_checkpoint_and_fail_closed(rendered):
    for job, name in (("flink-submit-pii", "cdc-application-etl"), ("flink-submit-bureau", "bureau-aggregation-etl")):
        pod = _by(rendered, "Job", job)["spec"]["template"]["spec"]
        script = pod["containers"][0]["command"][2]
        assert "set -euo pipefail" in script
        assert f"latest_checkpoint.py {name}" in script
        assert '${RESTORE:+-s "$RESTORE"}' in script
        assert "|| RESTORE" not in script  # a listing failure must not fall through to a fresh start
        assert any(v["name"] == "checkpoint-tools" for v in pod["volumes"])
    tools = _by(rendered, "ConfigMap", "flink-checkpoint-tools")
    assert tools["data"]["latest_checkpoint.py"] == (OVERLAY / "latest_checkpoint.py").read_text()


def test_state_store_is_durable_and_secret_comes_from_a_secret(rendered):
    assert _by(rendered, "PersistentVolumeClaim", "flink-state-minio")
    pod = _by(rendered, "Deployment", "flink-state-minio")["spec"]["template"]["spec"]
    assert pod["volumes"][0]["persistentVolumeClaim"]["claimName"] == "flink-state-minio"
    text = yaml.safe_dump(rendered)
    assert "MINIO_ROOT_PASSWORD" in text and "secretKeyRef" in text
    assert not any(d["kind"] == "Secret" for d in rendered)
