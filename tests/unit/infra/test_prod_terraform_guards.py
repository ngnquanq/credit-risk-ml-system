"""scripts/prod-terraform.sh refuses unsafe input before it can reach Terraform or any state backend."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts/prod-terraform.sh"


def _run(tmp_path, args, env_extra, aws_account="111111111111"):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in (("aws", f'#!/bin/sh\necho {aws_account}\n'), ("terraform", '#!/bin/sh\necho "terraform must not run" >&2\nexit 99\n')):
        path = bin_dir / name
        path.write_text(body)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path), **env_extra}
    return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=30)


GOOD = {"AWS_PROD_ACCOUNT_ID": "222222222222", "TF_PROD_STATE_BUCKET": "crs-prod-tfstate"}


@pytest.mark.parametrize("args", [[], ["nonsense", "plan"], ["eks-oss"], ["eks-oss", "destroy"]])
def test_unknown_target_or_operation_is_refused(tmp_path, args):
    result = _run(tmp_path, args, GOOD)
    assert result.returncode == 2 and "terraform must not run" not in result.stderr


def test_missing_or_malformed_account_id_is_refused(tmp_path):
    for bad in ({}, {"AWS_PROD_ACCOUNT_ID": "123"}, {"AWS_PROD_ACCOUNT_ID": "12345678901x"}):
        result = _run(tmp_path, ["eks-oss", "plan"], {**GOOD, **bad} if bad else {"TF_PROD_STATE_BUCKET": "crs-prod-tfstate"})
        assert result.returncode == 2 and "AWS_PROD_ACCOUNT_ID" in result.stderr


def test_missing_or_malformed_state_bucket_is_refused(tmp_path):
    for bucket in ("", "UPPER", "-bad"):
        result = _run(tmp_path, ["aws-managed", "plan"], {"AWS_PROD_ACCOUNT_ID": "222222222222", "TF_PROD_STATE_BUCKET": bucket})
        assert result.returncode == 2 and "TF_PROD_STATE_BUCKET" in result.stderr


def test_caller_identity_must_match_the_expected_production_account(tmp_path):
    result = _run(tmp_path, ["eks-oss", "apply"], GOOD, aws_account="111111111111")
    assert result.returncode == 2
    assert "does not match AWS_PROD_ACCOUNT_ID" in result.stderr and "terraform must not run" not in result.stderr
