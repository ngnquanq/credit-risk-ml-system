"""Secrets at rest (O2, O7): key files read by the settings loader, manifests mount them, etcd encryption script."""

import re
import subprocess
from pathlib import Path

import pytest
import yaml
from loguru import logger
from core.config import Settings, read_secret_file

ROOT = Path(__file__).resolve().parents[3]
KEK = "k1:" + "A" * 43 + "="
HMAC = "B" * 43 + "="


@pytest.fixture
def caplog_messages():
    messages = []
    sink = logger.add(lambda m: messages.append(m.record["message"]), level="WARNING")
    yield messages
    logger.remove(sink)


def _settings(monkeypatch, **env):
    for name in ("APP_PII_KEKS", "APP_PII_HMAC_KEY", "APP_PII_LEGACY_KEKS",
                 "APP_PII_KEKS_FILE", "APP_PII_HMAC_KEY_FILE", "APP_PII_LEGACY_KEKS_FILE"):
        monkeypatch.delenv(name, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return Settings(_env_file=None)


def test_keys_come_from_files(monkeypatch, tmp_path):
    (tmp_path / "keks").write_text(KEK + "\n")
    (tmp_path / "hmac").write_text(HMAC)
    s = _settings(monkeypatch, APP_PII_KEKS_FILE=str(tmp_path / "keks"), APP_PII_HMAC_KEY_FILE=str(tmp_path / "hmac"))
    assert s.pii_keks.get_secret_value() == KEK  # trailing newline is not part of the key
    assert s.pii_hmac_key.get_secret_value() == HMAC


def test_file_wins_over_environment_and_is_silent(monkeypatch, tmp_path, caplog_messages):
    (tmp_path / "keks").write_text(KEK)
    s = _settings(monkeypatch, APP_PII_KEKS_FILE=str(tmp_path / "keks"), APP_PII_KEKS="k9:" + "C" * 43 + "=")
    assert s.pii_keks.get_secret_value() == KEK
    assert not [m for m in caplog_messages if "dev fallback" in m]


def test_environment_variable_is_a_dev_fallback_that_warns_without_the_value(monkeypatch, caplog_messages):
    s = _settings(monkeypatch, APP_PII_KEKS=KEK)
    assert s.pii_keks.get_secret_value() == KEK
    warnings = [m for m in caplog_messages if "dev fallback" in m]
    assert len(warnings) == 1 and "APP_PII_KEKS_FILE" in warnings[0] and KEK not in warnings[0]


def test_nothing_set_stays_unset_and_quiet(monkeypatch, caplog_messages):
    s = _settings(monkeypatch)
    assert s.pii_keks is None and s.pii_hmac_key is None
    assert not [m for m in caplog_messages if "dev fallback" in m]


def test_missing_or_empty_file_fails_closed_without_the_content(monkeypatch, tmp_path):
    with pytest.raises(RuntimeError, match="cannot be read"):
        read_secret_file(str(tmp_path / "absent"))
    (tmp_path / "empty").write_text("\n")
    with pytest.raises(RuntimeError, match="is empty"):
        read_secret_file(str(tmp_path / "empty"))
    with pytest.raises(RuntimeError):
        _settings(monkeypatch, APP_PII_HMAC_KEY_FILE=str(tmp_path / "absent"), APP_PII_HMAC_KEY=HMAC)


def test_key_values_are_not_in_repr(monkeypatch, tmp_path):
    (tmp_path / "keks").write_text(KEK)
    s = _settings(monkeypatch, APP_PII_KEKS_FILE=str(tmp_path / "keks"))
    assert KEK not in repr(s) and KEK not in str(s)


def _api_deployment():
    docs = list(yaml.safe_load_all((ROOT / "services/loan-api/deploy/api/05-api.yaml").read_text()))
    return next(d for d in docs if d and d["kind"] == "Deployment")


def test_api_mounts_the_keys_read_only_and_keeps_them_out_of_env():
    pod = _api_deployment()["spec"]["template"]["spec"]
    container = pod["containers"][0]
    env = {e["name"]: e for e in container["env"]}
    assert env["APP_PII_KEKS_FILE"]["value"].startswith("/var/run/crs-keys/")
    assert env["APP_PII_HMAC_KEY_FILE"]["value"].startswith("/var/run/crs-keys/")
    # no env entry and no envFrom may deliver the key entries
    for e in container["env"]:
        ref = (e.get("valueFrom") or {}).get("secretKeyRef") or {}
        assert ref.get("key") not in {"APP_PII_KEKS", "APP_PII_HMAC_KEY"}
    assert not [f for f in container.get("envFrom", []) if "secretRef" in f]
    volume = next(v for v in pod["volumes"] if v["name"] == "pii-keys")
    assert volume["secret"]["defaultMode"] == 0o400
    assert {i["key"] for i in volume["secret"]["items"]} == {"APP_PII_KEKS", "APP_PII_HMAC_KEY"}
    mount = next(m for m in container["volumeMounts"] if m["name"] == "pii-keys")
    assert mount["readOnly"] is True and pod["securityContext"]["fsGroup"] == 10001


def test_no_manifest_puts_key_material_in_env():
    offenders = []
    for path in list((ROOT / "services").rglob("deploy/**/*.yaml")) + list((ROOT / "platform/targets").rglob("*.yaml")):
        text = path.read_text()
        if re.search(r"key: (APP_PII_KEKS|APP_PII_HMAC_KEY)\b", text) and "defaultMode" not in text:
            offenders.append(str(path.relative_to(ROOT)))
    assert not offenders, offenders


def test_etcd_encryption_script_and_make_target():
    script = (ROOT / "scripts/security/etcd_encryption.sh").read_text()
    assert subprocess.run(["bash", "-n", str(ROOT / "scripts/security/etcd_encryption.sh")]).returncode == 0
    assert "aescbc" in script and "identity: {}" in script          # identity last: old data stays readable
    assert "umask 077" in script and "chmod 600" in script
    assert "--encryption-provider-config=" in script and "kubectl replace -f -" in script
    assert "--print-value-only" in script and "k8s:enc:" in script
    mk = (ROOT / "make/security.mk").read_text()
    assert "k8s-etcd-encryption:" in mk and "etcd_encryption.sh" in mk
