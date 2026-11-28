"""Shared Terraform modules: secret-store prefix, iam secret path list, optional dedicated KMS keys (read from the HCL text)."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
TF = ROOT / "infra/terraform"
A = (TF / "targets/eks-oss/main.tf").read_text()
B = (TF / "targets/aws-managed/main.tf").read_text()


def _module(text: str, name: str) -> str:
    start = text.index(f'module "{name}"')
    return text[start : text.index("\n}\n", start)]


def test_secret_store_prefix_defaults_to_crs_and_names_use_it():
    text = (TF / "modules/secret-store/main.tf").read_text()
    assert re.search(r'variable "name_prefix" \{[^}]*default\s+= "crs/"', text, re.S)
    assert 'name                    = "${var.name_prefix}${each.value}"' in text
    assert '"crs/${' not in text


def test_targets_keep_crs_paths_so_external_secrets_still_match():
    assert "name_prefix" not in _module(A, "secrets")  # default crs/
    assert 'name_prefix  = "${var.secret_prefix}/"' in _module(B, "secrets")
    assert re.search(r'variable "secret_prefix" \{[^}]*default\s+= "crs"', B, re.S)
    assert "count        = var.create_secret_containers ? 1 : 0" in _module(B, "secrets")


def test_iam_takes_a_list_and_still_accepts_the_deprecated_single_string():
    text = (TF / "modules/iam/main.tf").read_text()
    assert re.search(r'variable "secrets_path_arns" \{\s*type\s+= list\(string\)\s*default\s+= \[\]', text)
    assert re.search(r'variable "secrets_path_arn" \{\s*type\s+= string\s*default\s+= null', text)
    assert "Deprecated" in text
    assert "concat(var.secrets_path_arns, var.secrets_path_arn == null" in text
    assert "resources = local.secrets_path_arns" in text
    for target in (A, B):
        assert re.search(r"secrets_path_arns = \[\"arn:aws:secretsmanager:", _module(target, "iam"))
        assert "secrets_path_arn " not in _module(target, "iam")


def test_kms_dedicated_keys_are_optional_rotated_and_aliased():
    text = (TF / "modules/kms/main.tf").read_text()
    assert re.search(r'variable "dedicated_keys" \{\s*type\s+= set\(string\)\s*default\s+= \[\]', text)
    for key in ("rds", "msk", "elasticache"):
        assert re.search(rf'optional_keys = \{{.*?\b{key}\s+= "', text, re.S)
    assert "if contains(var.dedicated_keys, k)" in text
    assert "enable_key_rotation     = true" in text
    assert "policy                  = data.aws_iam_policy_document.key.json" in text
    assert 'name          = "alias/${var.name_prefix}-${each.key}"' in text
    # the five base keys, and their for_each keys, are unchanged
    base = re.search(r"base_keys = \{(.*?)\n  \}", text, re.S).group(1)
    assert re.findall(r"^\s+([a-z0-9-]+)\s+=", base, re.M) == ["ebs", "eks-secrets", "pii-kek", "s3", "secrets"]


def test_target_a_creates_no_dedicated_keys_and_target_b_uses_them():
    assert "dedicated_keys" not in _module(A, "kms")
    assert 'dedicated_keys = ["rds", "msk", "elasticache"]' in _module(B, "kms")
    for module, key in (("rds", "rds"), ("msk", "msk"), ("elasticache", "elasticache")):
        assert f'kms_key_arn                 = module.kms.key_arns["{key}"]' in _module(B, module) or f'kms_key_arn                = module.kms.key_arns["{key}"]' in _module(B, module)


@pytest.mark.skipif(shutil.which("terraform") is None, reason="terraform not installed")
def test_terraform_fmt_is_clean():
    result = subprocess.run(["terraform", "fmt", "-check", "-recursive", str(TF)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout
