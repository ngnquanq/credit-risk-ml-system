"""The snapshot writer is limited to the snapshot bucket and the setup script never prints a secret."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
POLICY = ROOT / "platform/ml/training-data-storage/snapshot-writer/policy.json"
SCRIPT = (ROOT / "scripts/lab/snapshot_writer.sh").read_text()


def test_policy_allows_only_put_get_list_on_the_snapshot_bucket():
    statements = json.loads(POLICY.read_text())["Statement"]
    assert {a for s in statements for a in s["Action"]} == {"s3:PutObject", "s3:GetObject", "s3:ListBucket"}
    assert {r for s in statements for r in s["Resource"]} == {
        "arn:aws:s3:::credit-risk-snapshots", "arn:aws:s3:::credit-risk-snapshots/*"}
    assert all(s["Effect"] == "Allow" for s in statements)


def test_script_keeps_root_in_the_pod_and_secrets_off_the_command_line():
    assert "MINIO_ROOT_PASSWORD" in SCRIPT
    assert "--from-literal=AWS_SECRET_ACCESS_KEY" not in SCRIPT
    assert "chmod 600" in SCRIPT and "trap 'rm -rf \"$tmp\"' EXIT" in SCRIPT
    assert "set -x" not in SCRIPT and 'echo "$pw"' not in SCRIPT


def test_make_target_exists():
    assert "k8s-snapshot-writer:" in (ROOT / "make/kfp.mk").read_text()


def test_airflow_evidence_policy_cannot_write_snapshots_and_the_script_prints_no_secret():
    policy = json.loads((POLICY.parent / "airflow-evidence-policy.json").read_text())["Statement"]
    writes = [r for s in policy if "s3:PutObject" in s["Action"] for r in s["Resource"]]
    assert writes == ["arn:aws:s3:::credit-risk-snapshots/model-monitoring/policy-review/*"]
    assert not any("s3:DeleteObject" in s["Action"] for s in policy)
    script = (ROOT / "scripts/lab/airflow_monitoring_access.sh").read_text()
    assert "MINIO_ROOT_PASSWORD" in script and "set -x" not in script
    assert "k8s-airflow-monitoring-access:" in (ROOT / "make/kfp.mk").read_text()


def test_airflow_snapshot_policy_is_read_only():
    policy = json.loads((POLICY.parent / "airflow-snapshots-policy.json").read_text())["Statement"]
    assert {a for s in policy for a in s["Action"]} == {"s3:ListBucket", "s3:GetObject"}
