"""render_outputs.py and put_secrets.py of target eks-oss: pure functions, no AWS, no cluster."""

import json
import sys
from pathlib import Path

import pytest

TF = Path(__file__).resolve().parents[3] / "infra/terraform/targets/eks-oss"
sys.path.insert(0, str(TF))

import put_secrets  # noqa: E402
import render_outputs  # noqa: E402

OUTPUTS = {
    "region": {"value": "us-east-1", "type": "string"},
    "cluster_name": {"value": "crs-eks-oss"},
    "bucket_names": {"value": {"loan-documents": "loan-documents", "feast-registry": "feast-registry"}},
    "kms_aliases": {"value": {"pii-kek": "alias/crs-pii-kek"}},
    "emulator_endpoint": {"value": "https://192.168.49.50:9297"},
    "irsa_role_arns": {"value": {"api-service": "arn:aws:iam::1:role/api"}},
    "irsa_service_accounts": {"value": {"api-service": "api-gateway/api-service"}},
    "ecr_repository_urls": {"value": {"promoter": "1.dkr.ecr.us-east-1.amazonaws.com/crs/promoter"}},
}


def test_test_render_has_endpoint_buckets_and_kms_keys_but_no_prod_pieces():
    files = render_outputs.render(OUTPUTS, "test")
    config = dict(line.split("=", 1) for line in files["target-config.env"].splitlines())
    assert config["AWS_ENDPOINT_URL"] == "https://192.168.49.50:9297"  # KMS and Secrets Manager
    assert not any(k.startswith(("S3_", "BUCKET_")) for k in config)  # object storage is MinIO: nothing rendered for it
    assert config["APP_PII_KMS_KEYS"] == "kms1:alias/crs-pii-kek"
    assert "irsa/kustomization.yaml" not in files and "ecr-images/kustomization.yaml" not in files
    assert "AWS_ENDPOINT_URL" in files["api-config/kustomization.yaml"]


def test_prod_render_uses_the_real_endpoint_and_annotates_service_accounts():
    files = render_outputs.render({**OUTPUTS, "emulator_endpoint": {"value": ""}}, "prod")
    assert "S3_ENDPOINT_URL" not in files["target-config.env"]
    s3 = render_outputs.render({**OUTPUTS, "emulator_endpoint": {"value": ""}}, "prod", object_store="s3")["target-config.env"]
    assert "S3_ENDPOINT_URL=https://s3.us-east-1.amazonaws.com" in s3 and "S3_HOST_PORT=s3.us-east-1.amazonaws.com:443" in s3
    assert "eks.amazonaws.com/role-arn: arn:aws:iam::1:role/api" in files["irsa/kustomization.yaml"]
    assert "newName: 1.dkr.ecr.us-east-1.amazonaws.com/crs/promoter" in files["ecr-images/kustomization.yaml"]
    assert "AWS_ENDPOINT_URL" not in files["api-config/kustomization.yaml"]


def test_test_render_needs_the_emulator_endpoint_and_a_pii_alias():
    with pytest.raises(ValueError):
        render_outputs.render({**OUTPUTS, "emulator_endpoint": {"value": ""}}, "test")
    with pytest.raises(ValueError):
        render_outputs.render({**OUTPUTS, "kms_aliases": {"value": {}}}, "test")


def test_main_writes_the_files(tmp_path):
    source = tmp_path / "out.json"
    source.write_text(json.dumps(OUTPUTS))
    assert render_outputs.main(["--env", "test", "--out-dir", str(tmp_path / "r"), "--input", str(source)]) == 0
    assert (tmp_path / "r/target-config.env").exists()


def test_payloads_match_the_secret_mappings_and_skip_what_is_missing():
    env = {"OPS_DB_PASSWORD": "pw1", "MINIO_ACCESS_KEY": "ak", "MINIO_SECRET_KEY": "sk", "APP_PII_KEKS": "k1:abc", "APP_PII_HMAC_KEY": "h",
           "API_DB_PASSWORD": "a", "RECORDER_DB_PASSWORD": "r"}
    payloads, missing = put_secrets.build_payloads(env)
    assert json.loads(payloads["data-services/db-secrets"]) == {"POSTGRES_PASSWORD": "pw1"}
    assert set(json.loads(payloads["api-gateway/api-secrets"])) == {"OPS_DB_PASSWORD", "MINIO_ACCESS_KEY", "MINIO_SECRET_KEY", "APP_PII_KEKS", "APP_PII_HMAC_KEY",
                                                                   "API_DB_PASSWORD", "RECORDER_DB_PASSWORD"}
    assert "identity/keycloak-clients" in missing and "STAFF_PORTAL_CLIENT_SECRET" in missing["identity/keycloak-clients"]


def test_emulator_credentials_replace_every_s3_key_pair_only():
    env = {"OPS_DB_PASSWORD": "pw", "MINIO_ACCESS_KEY": "ak", "MINIO_SECRET_KEY": "sk", "APP_PII_KEKS": "k", "APP_PII_HMAC_KEY": "h", "API_DB_PASSWORD": "a", "RECORDER_DB_PASSWORD": "r",
           "TRITON_READER_ACCESS_KEY": "t1", "TRITON_READER_SECRET_KEY": "t2"}
    payloads, _ = put_secrets.build_payloads(env, ("EMU_AK", "EMU_SK"))
    assert json.loads(payloads["model-serving/triton-models-reader"]) == {"AWS_ACCESS_KEY_ID": "EMU_AK", "AWS_SECRET_ACCESS_KEY": "EMU_SK"}
    api = json.loads(payloads["api-gateway/api-secrets"])
    assert api["MINIO_ACCESS_KEY"] == "EMU_AK" and api["OPS_DB_PASSWORD"] == "pw"
    assert json.loads(payloads["data-services/minio-root-credentials"])["MINIO_ROOT_USER"] == "ak"


def test_eks_oss_s3_style_secrets_carry_the_minio_keys_without_emulator_credentials():
    env = {"MINIO_ACCESS_KEY": "ak", "MINIO_SECRET_KEY": "sk", "TRITON_READER_ACCESS_KEY": "t1", "TRITON_READER_SECRET_KEY": "t2",
           "OPS_DB_PASSWORD": "pw", "APP_PII_KEKS": "k", "APP_PII_HMAC_KEY": "h", "API_DB_PASSWORD": "a", "RECORDER_DB_PASSWORD": "r"}
    payloads, _ = put_secrets.build_payloads(env)
    assert json.loads(payloads["model-serving/triton-models-reader"]) == {"AWS_ACCESS_KEY_ID": "t1", "AWS_SECRET_ACCESS_KEY": "t2"}
    assert json.loads(payloads["api-gateway/api-secrets"])["MINIO_ACCESS_KEY"] == "ak"
    makefile = (TF.parents[3] / "make/eks-oss.mk").read_text()
    recipe = makefile.split("target-eks-oss-put-secrets:", 1)[1].split("\n.PHONY:", 1)[0]
    assert "--emulator-credentials" not in recipe


def test_secret_mappings_have_a_source_entry_and_a_terraform_container_or_are_provisioned_separately():
    import re

    es = TF.parents[3] / "platform/foundation/external-secrets"
    mappings = (es / "secret-mappings/external-secrets.yaml").read_text() + "".join(
        p.read_text() for p in sorted((es / "components").glob("*/external-secret.yaml")))
    wanted = set(re.findall(r"key: crs/([a-z0-9-]+/[a-z0-9-]+)", mappings))
    separately_provisioned = {"monitoring/drift-discord"}
    assert wanted == set(put_secrets.SOURCES) | separately_provisioned
    tf = (TF / "main.tf").read_text()
    assert all(f'"{name}"' in tf for name in put_secrets.SOURCES)


def test_dry_run_never_prints_a_value(tmp_path, capsys):
    env_file = tmp_path / "e.env"
    env_file.write_text("OPS_DB_PASSWORD=super-secret-value\nMINIO_ACCESS_KEY=a\nMINIO_SECRET_KEY=b\nAPP_PII_KEKS=c\nAPP_PII_HMAC_KEY=d\n")
    assert put_secrets.main(["--env-file", str(env_file)]) == 0
    out = capsys.readouterr().out
    assert "dry-run  crs/data-services/db-secrets" in out and "super-secret-value" not in out


def test_kafka_client_users_are_generated_distinct_url_safe_and_kept_on_rerun():
    env = {"KAFKA_SASL_USERNAME": "shared-user", "KAFKA_SASL_PASSWORD": "shared-pw", "KNATIVE_KAFKA_PROTOCOL": "SASL_SSL",
           "KNATIVE_KAFKA_SASL_MECHANISM": "SCRAM-SHA-512", "KNATIVE_KAFKA_CA_CRT": "CA"}
    payloads, missing = put_secrets.build_payloads(env)
    names = ("kserve/knative-kafka-auth", "knative-eventing/knative-channel-kafka-auth", "kserve/model-monitoring-kafka-credentials")
    assert not [n for n in names if n in missing]
    pairs = []
    for name in names:
        obj = json.loads(payloads[name])
        user = next(v for k, v in obj.items() if k in ("user", "KAFKA_SASL_USERNAME"))
        password = next(v for k, v in obj.items() if k in ("password", "KAFKA_SASL_PASSWORD"))
        pairs.append((user, password))
        assert user != "shared-user" and password != "shared-pw"
        assert len(password) >= 32 and all(c.isalnum() or c in "_-" for c in password)  # no "," or "]"
    assert len({u for u, _ in pairs}) == 3 and len({p for _, p in pairs}) == 3
    assert json.loads(payloads[names[1]])["ca.crt"] == "CA" and json.loads(payloads[names[0]])["protocol"] == "SASL_SSL"
    again, _ = put_secrets.build_payloads(env, existing={n: json.loads(payloads[n]) for n in names})
    assert all(again[n] == payloads[n] for n in names)  # an applied password is not rotated by a re-run


def test_kafka_client_user_secrets_have_terraform_containers():
    tf = (TF / "main.tf").read_text()
    for name in put_secrets.GENERATED:
        assert f'"{name}"' in tf


def test_prod_secret_writer_refuses_missing_inputs_before_aws(monkeypatch, capsys):
    import os
    from types import SimpleNamespace

    for source in (*put_secrets.SOURCES.values(), *put_secrets.EXTRA_SOURCES.values()):
        for name in source.values():
            monkeypatch.delenv(name, raising=False)

    def unexpected_client(*args, **kwargs):
        pytest.fail("missing inputs must fail before calling AWS")

    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=unexpected_client))
    assert put_secrets.main(["--env", "prod", "--apply"]) == 2
    error = capsys.readouterr().err
    assert "OPS_DB_PASSWORD" in error and "TRITON_READER_ACCESS_KEY" not in error
    assert os.environ.get("AWS_IGNORE_CONFIGURED_ENDPOINT_URLS") is None


def test_prod_secret_writer_checks_account_then_writes_only_active_values(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    for source in (*put_secrets.SOURCES.values(), *put_secrets.EXTRA_SOURCES.values()):
        for name in source.values():
            monkeypatch.setenv(name, "synthetic-test-input")
    monkeypatch.setenv("AWS_PROD_ACCOUNT_ID", "123456789012")
    monkeypatch.delenv("AWS_IGNORE_CONFIGURED_ENDPOINT_URLS", raising=False)
    sts = Mock()
    secrets = Mock()
    secrets.get_secret_value.return_value = {"SecretString": '{"password": "keep-existing"}'}
    client = Mock(side_effect=lambda service, **_: sts if service == "sts" else secrets)
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=client))
    sts.get_caller_identity.return_value = {"Account": "555555555555"}
    with pytest.raises(SystemExit):
        put_secrets.main(["--env", "prod", "--apply"])
    secrets.put_secret_value.assert_not_called()
    sts.get_caller_identity.return_value = {"Account": "123456789012"}
    assert put_secrets.main(["--env", "prod", "--apply"]) == 0
    written = {call.kwargs["SecretId"]: json.loads(call.kwargs["SecretString"])
               for call in secrets.put_secret_value.call_args_list}
    assert "MINIO_ACCESS_KEY" not in written["crs/api-gateway/api-secrets"]
    assert "crs/model-serving/triton-models-reader" not in written
    assert written["crs/kserve/knative-kafka-auth"]["password"] == "keep-existing"
