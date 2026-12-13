import shutil
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = Path("scripts/sync_shared_modules.py")
KAFKA_SOURCE = "libs/transport_security/kafka_security.py"
TRACE_SOURCE = "libs/observability/tracing.py"
COPIES = {
    "services/feature-store/feast_repo/kafka_security.py": KAFKA_SOURCE,
    "services/stream-features/flink/jobs/kafka_security.py": KAFKA_SOURCE,
    "services/feature-store/feast_repo/application_trace.py": TRACE_SOURCE,
}


@pytest.fixture
def checkout(tmp_path):
    (tmp_path / SCRIPT).parent.mkdir()
    shutil.copyfile(ROOT / SCRIPT, tmp_path / SCRIPT)
    for path, source in {KAFKA_SOURCE: KAFKA_SOURCE, TRACE_SOURCE: TRACE_SOURCE, **COPIES}.items():
        destination = tmp_path / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(f"# {source}\n".encode())
    return tmp_path


def run_sync(checkout, *args):
    return subprocess.run(
        [sys.executable, str(checkout / SCRIPT), *args], cwd=checkout.parent, capture_output=True, text=True
    )


def test_check_reports_each_differing_copy_without_writing(checkout):
    for copy in COPIES:
        (checkout / copy).write_bytes(b"# drift\r\n")

    result = run_sync(checkout, "--check")

    assert result.returncode == 1
    for copy in COPIES:
        assert copy in result.stdout
        assert (checkout / copy).read_bytes() == b"# drift\r\n"


def test_check_passes_when_copies_match(checkout):
    result = run_sync(checkout, "--check")

    assert result.returncode == 0, result.stderr


def test_write_mode_fixes_drift_and_recreates_missing_copy(checkout):
    for copy in COPIES:
        (checkout / copy).write_bytes(b"# drift\n")
    (checkout / next(iter(COPIES))).unlink()

    result = run_sync(checkout)

    assert result.returncode == 0, result.stderr
    for copy, source in COPIES.items():
        assert (checkout / copy).read_bytes() == (checkout / source).read_bytes()
