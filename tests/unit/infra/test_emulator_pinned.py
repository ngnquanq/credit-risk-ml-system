"""The AWS Emulator image is built from one pinned, signature-checked package; nothing floats."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DOCKERFILE = (ROOT / "infra/emulator/Dockerfile").read_text()
RUN_SH = (ROOT / "infra/emulator/run.sh").read_text()


def test_emulator_version_is_pinned_to_a_release():
    assert re.search(r"^ARG EMULATOR_VERSION=\d+\.\d+\.\d+$", DOCKERFILE, re.M)


def test_package_url_uses_the_version_not_latest():
    assert "aws-emulator-${EMULATOR_VERSION}-1-x86_64.rpm" in DOCKERFILE
    assert "/latest/" not in DOCKERFILE


def test_package_signature_is_verified_against_the_published_fingerprint():
    assert "gpg --verify" in DOCKERFILE
    assert "98BCF336A3BE53B734E967C52E5BF49BD940F624" in DOCKERFILE


def test_runs_as_non_root_with_telemetry_off():
    assert re.search(r"^USER 1000$", DOCKERFILE, re.M)
    assert "--telemetry" in DOCKERFILE and "off" in DOCKERFILE


def test_run_script_image_tag_matches_the_pinned_version():
    version = re.search(r"^ARG EMULATOR_VERSION=(\S+)$", DOCKERFILE, re.M).group(1)
    assert f"crs/aws-emulator:{version}" in RUN_SH
    assert ":latest" not in RUN_SH
