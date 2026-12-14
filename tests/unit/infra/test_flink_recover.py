"""flink_recover.py splits the checkpoint overlay into infrastructure and the two submission Jobs and sets the cold-start mode."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("flink_recover", ROOT / "scripts/test-env/flink_recover.py")
flink_recover = importlib.util.module_from_spec(spec)
spec.loader.exec_module(flink_recover)


def _docs(*, jobs=("flink-submit-pii", "flink-submit-bureau")):
    docs = [
        {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "flink-config"}, "data": {"FLINK_SCAN_STARTUP_MODE": "old"}},
        {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "flink-jobmanager"}},
    ]
    docs += [{"apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": name}} for name in jobs]
    return yaml.safe_dump_all(docs)


@pytest.mark.parametrize("mode", ["earliest-offset", "latest-offset"])
def test_jobs_are_separated_and_the_cold_start_mode_is_written(mode):
    infrastructure, jobs = flink_recover.prepare_manifests(_docs(), mode)
    assert {j["metadata"]["name"] for j in jobs} == flink_recover.SUBMIT_JOBS
    assert all(r["kind"] != "Job" for r in infrastructure)
    config = next(r for r in infrastructure if r["kind"] == "ConfigMap")
    assert config["data"]["FLINK_SCAN_STARTUP_MODE"] == mode


def test_a_missing_submission_job_is_refused():
    with pytest.raises(ValueError, match="both Flink submission Jobs"):
        flink_recover.prepare_manifests(_docs(jobs=("flink-submit-pii",)), "earliest-offset")
