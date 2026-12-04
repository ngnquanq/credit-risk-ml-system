"""Target aws-managed (P3), Terraform: the settings that make the managed services safe and usable, read from the HCL text."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
MODULES = ROOT / "infra/terraform/modules"
TARGET = ROOT / "infra/terraform/targets/aws-managed"


def _hcl(path: Path) -> str:
    return path.read_text()


def _block(text: str, header: str) -> str:
    """Text of the brace block that starts at `header` (a resource line, a nested block name)."""
    start = text.index(header)
    depth = 0
    for i in range(text.index("{", start), len(text)):
        depth += text[i] == "{"
        depth -= text[i] == "}"
        if depth == 0:
            return text[start : i + 1]
    raise AssertionError(f"unbalanced block {header}")


def _tfvars(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text().splitlines():
        m = re.match(r"^\s*([a-z_]+)\s*=\s*(.+?)\s*(#.*)?$", line)
        if m and not line.lstrip().startswith("#"):
            values[m.group(1)] = m.group(2).strip('"')
    return values


def test_rds_has_logical_replication_tls_and_encryption():
    text = _hcl(MODULES / "rds/main.tf")
    group = _block(text, 'resource "aws_db_parameter_group" "this"')
    assert 'family      = "postgres15"' in group
    assert re.search(r'name\s+= "rds.logical_replication"\s+value\s+= "1"', group)
    assert "rds.force_ssl" in group
    instance = _block(text, 'resource "aws_db_instance" "this"')
    assert 'engine         = "postgres"' in instance and "engine_version = var.engine_version" in instance
    assert "storage_encrypted     = true" in instance
    assert "publicly_accessible     = false" in instance
    assert "password_wo" in instance and not re.search(r"^\s*password\s*=", instance, re.M), "the master password must be write-only"
    assert re.search(r'default\s+= "15"', _block(text, 'variable "engine_version"'))


def test_rds_and_the_other_services_admit_only_the_cluster_nodes():
    for module, port in (("rds", "5432"), ("msk", "9096"), ("elasticache", "6379")):
        text = _hcl(MODULES / module / "main.tf")
        rule = _block(text, "resource \"aws_vpc_security_group_ingress_rule\"")
        assert f"from_port                    = {port}" in rule
        assert "referenced_security_group_id" in rule and "cidr_ipv4" not in rule
        assert "0.0.0.0/0" not in text


def test_msk_is_tls_scram_kms_and_no_topic_auto_creation():
    text = _hcl(MODULES / "msk/main.tf")
    cluster = _block(text, 'resource "aws_msk_cluster" "this"')
    assert 'client_broker = "TLS"' in cluster and "in_cluster    = true" in cluster
    assert "unauthenticated = false" in cluster and re.search(r"scram\s+= true", cluster)
    assert "encryption_at_rest_kms_key_arn = var.kms_key_arn" in cluster
    assert "auto.create.topics.enable=false" in text
    assert "min.insync.replicas=${local.min_isr}" in text and "unclean.leader.election.enable=false" in text
    # SCRAM secrets: the AmazonMSK_ prefix and a CMK are mandatory; the value is write-only and ephemeral (never in the state)
    secret = _block(text, 'resource "aws_secretsmanager_secret" "scram"')
    assert re.search(r'name\s+= "AmazonMSK_\$\{var.name\}_\$\{each.key\}"', secret) and re.search(r"kms_key_id\s+= var.secrets_kms_key_arn", secret)
    assert "secret_string_wo" in _block(text, 'resource "aws_secretsmanager_secret_version" "scram"')
    assert 'ephemeral "random_password" "scram"' in text
    assert "aws_msk_scram_secret_association" in text
    assert "var.broker_count % length(var.client_subnet_ids) == 0" in cluster

    target_text = _hcl(TARGET / "main.tf")
    azs_block = _block(target_text, 'variable "azs"')
    az_count = len(re.findall(r'"us-east-1[a-z]"', azs_block))
    broker_block = _block(target_text, 'variable "msk_broker_count"')
    default_brokers = int(re.search(r"default\s+=\s+(\d+)", broker_block).group(1))
    assert az_count >= 3 and default_brokers % min(default_brokers, az_count) == 0


def test_elasticache_is_non_cluster_with_tls_auth_and_the_emulator_port_workaround():
    text = _hcl(MODULES / "elasticache/main.tf")
    group = _block(text, 'resource "aws_elasticache_replication_group" "this"')
    assert "transit_encryption_enabled = true" in group and "at_rest_encryption_enabled = true" in group
    assert "auth_token                 = random_password.auth.result" in group
    assert "num_node_groups" not in group and "cluster_mode" not in group, "Feast uses Lua and database 1: non-cluster mode only"
    assert re.search(r"lifecycle\s*\{\s*#[^\n]*\n\s*ignore_changes = \[port\]", group)
    assert "maxmemory-policy" in text and '"noeviction"' in text
    assert 'default     = "crs/feature-registry/feast-redis-auth"' in text, "the ExternalSecret feast-redis-auth reads this name"


def test_test_tfvars_use_one_broker_and_no_cloudwatch_and_prod_example_is_highly_available():
    test = _tfvars(TARGET / "test.tfvars")
    assert test["msk_broker_count"] == "1", "two or more emulator brokers advertise one address"
    assert test["emulator_endpoint"].startswith("https://192.168.49.50:")
    assert test["msk_enable_logs"] == test["redis_enable_logs"] == test["enable_flow_logs"] == "false"
    assert test["rds_deletion_protection"] == "false" and test["secret_recovery_window_days"] == "0"
    prod = _tfvars(TARGET / "prod.tfvars.example")
    assert int(prod["msk_broker_count"]) >= 2 and prod["rds_multi_az"] == "true"
    assert int(prod["redis_num_cache_clusters"]) >= 2
    assert prod["rds_deletion_protection"] == "true" and prod["rds_skip_final_snapshot"] == "false"
    assert "emulator_endpoint" not in prod


def test_target_composes_the_shared_modules_and_the_three_new_ones():
    text = _hcl(TARGET / "main.tf")
    for module, directory in (("network", "network"), ("kms", "kms"), ("eks", "eks"), ("ecr", "ecr"), ("storage", "storage"),
                              ("secrets", "secret-store"), ("iam", "iam"), ("rds", "rds"), ("msk", "msk"), ("elasticache", "elasticache")):
        assert re.search(rf'module "{module}" \{{\n\s+(count\s+=[^\n]+\n\s+)?source\s+= "../../modules/{directory}"', text), module
    # the master password and the rest of what is secret never has a default
    assert re.search(r'variable "rds_master_password" \{[^}]*ephemeral\s+= true', text)
    assert re.search(r"broker_count\s+= var.msk_broker_count", text)
    # the Kafka credentials and the Redis token are written by Terraform, so they are not empty containers of the secret-store module
    owned = ("kafka-client-credentials", "knative-kafka-auth", "feast-redis-auth", "feast-redis-server-auth")
    names = text.split("secret_names = [", 1)[1].split("\n  ]", 1)[0]
    assert not any(o in names for o in owned)


def test_provider_has_the_managed_service_endpoints_for_the_emulator():
    text = _hcl(TARGET / "provider.tf")
    for service in ("rds", "kafka", "elasticache"):
        assert re.search(rf"{service}\s+= var.emulator_endpoint", text)
    assert 'target = "aws-managed"' in text


def test_versions_are_pinned():
    text = _hcl(TARGET / "versions.tf")
    assert 'version = "= 5.100.0"' in text and 'version = "= 3.7.2"' in text


def test_outputs_keep_the_names_the_eks_oss_renderer_reads():
    text = _hcl(TARGET / "outputs.tf")
    for name in ("region", "cluster_name", "bucket_names", "kms_aliases", "irsa_role_arns", "irsa_service_accounts", "ecr_repository_urls", "emulator_endpoint",
                 "rds_address", "msk_bootstrap_brokers_sasl_scram", "redis_primary_endpoint"):
        assert f'output "{name}"' in text


def test_expected_ca_pem_is_amazon_root_ca_1():
    pem = (TARGET / "AmazonRootCA1.pem").read_text()
    assert pem.startswith("-----BEGIN CERTIFICATE-----")
    if shutil.which("openssl"):
        out = subprocess.run(["openssl", "x509", "-noout", "-fingerprint", "-sha256"], input=pem, capture_output=True, text=True).stdout
        assert out.strip().endswith("8E:CD:E6:88:4F:3D:87:B1:12:5B:A3:1A:C3:FC:B1:3D:70:16:DE:7F:57:CC:90:4F:E1:CB:97:C6:AE:98:19:6E")


@pytest.mark.skipif(shutil.which("terraform") is None, reason="terraform not installed")
def test_terraform_fmt_is_clean():
    result = subprocess.run(
        ["terraform", "fmt", "-check", "-recursive", str(MODULES / "rds"), str(MODULES / "msk"), str(MODULES / "elasticache"), str(TARGET)],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout
