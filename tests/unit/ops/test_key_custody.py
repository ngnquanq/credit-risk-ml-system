"""Key custody (O1, O4, O5): audit events for key operations, the REST rotation backend, the CronJob, the backup scripts."""

import asyncio
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml
from audit.key_events import KEY_ACTIONS, key_operation_event
from audit.writer import InMemoryAuditWriter

ROOT = Path(__file__).resolve().parents[3]


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


rot = _load("rotate_signing_key_kc", "scripts/ops/rotate_signing_key.py")
rewrap = _load("rewrap_pii_kc", "scripts/ops/rewrap_pii.py")
render = _load("render_rotation_configmap", "scripts/security/render_rotation_configmap.py")


# ---- O4: events ----------------------------------------------------------------------------------------------------

def test_key_event_keeps_ids_and_digest_and_drops_everything_else():
    e = key_operation_event("key_backup", actor="ops:a", key_ids=["k2", "h1", "k2"], ciphertext_sha256="ab" * 32,
                            secret="should-not-survive")
    assert e.details["key_ids"] == ["h1", "k2"] and e.details["ciphertext_sha256"] == "ab" * 32
    assert "secret" not in e.details and e.action == "key_backup" and e.actor_sub == "ops:a"


@pytest.mark.parametrize("bad", ["k1:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=", "x" * 65, "a b", ""])
def test_key_event_refuses_anything_that_looks_like_key_material(bad):
    with pytest.raises(ValueError):
        key_operation_event("pii_rewrap", actor="ops:a", key_ids=[bad])


def test_key_event_refuses_unknown_action_and_covers_the_four_operations():
    with pytest.raises(ValueError):
        key_operation_event("delete_everything", actor="x", key_ids=["k1"])
    assert {"pii_rewrap", "hmac_key_version_change", "signing_key_rotation", "key_backup"} <= KEY_ACTIONS


def test_key_events_enter_the_hash_chain():
    async def go():
        w = InMemoryAuditWriter()
        await w.record(key_operation_event("pii_rewrap", actor="ops:a", key_ids=["k1", "k2"]))
        await w.record(key_operation_event("signing_key_rotation", actor="service:signing-key-rotation",
                                           key_ids=["kid-1"], realm="staff", step="add"))
        return w, await w.chain_intact()

    w, intact = asyncio.run(go())
    assert intact and w.events[1]["details"]["realm"] == "staff"


def test_rewrap_run_audits_kek_run_and_hmac_version_change(monkeypatch):
    captured = []

    async def fake_record(url, event):
        captured.append(event)

    monkeypatch.setattr("audit.key_events.record_key_operation", fake_record)
    report = rewrap.Report(run_id="r1", mode="apply", operator="op", active_key_id="k2", active_hmac_id="h2",
                           started_at="t", recompute_hmac=True, hmac_recomputed=3)
    report.tokens_before.update({"k1": 5})
    report.tokens_after.update({"k2": 5})
    report.hmac_before.update({"h1": 3})
    report.hmac_after.update({"h2": 3})
    asyncio.run(rewrap.record_in_audit(report, "postgresql+asyncpg://unused"))
    assert [e.action for e in captured] == ["pii_rewrap", "hmac_key_version_change"]
    assert captured[0].details["key_ids"] == ["k1", "k2"] and captured[1].details["key_ids"] == ["h1", "h2"]


def test_rewrap_without_hmac_recompute_writes_no_hmac_event(monkeypatch):
    captured = []

    async def fake_record(url, event):
        captured.append(event)

    monkeypatch.setattr("audit.key_events.record_key_operation", fake_record)
    report = rewrap.Report(run_id="r2", mode="dry-run", operator="op", active_key_id="k2", active_hmac_id="h2", started_at="t")
    asyncio.run(rewrap.record_in_audit(report, "x"))
    assert [e.action for e in captured] == ["pii_rewrap"]


# ---- rotation: audit sink and REST backend --------------------------------------------------------------------------

def test_rotation_audit_goes_to_the_sink_and_a_failing_sink_is_reported(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(rot, "AUDIT_SINK", lambda *a: seen.append(a))
    monkeypatch.setattr(rot, "AUDIT_FAILED", False)
    rot.audit("staff", "add", "ok", ["kid1"])
    assert seen == [("staff", "add", "ok", ["kid1"])] and rot.AUDIT_FAILED is False

    def boom(*a):
        raise RuntimeError("db down")

    monkeypatch.setattr(rot, "AUDIT_SINK", boom)
    rot.audit("staff", "add", "ok", ["kid1"])
    assert rot.AUDIT_FAILED is True
    assert "audit record not written" in capsys.readouterr().err


class FakeKeycloak:
    def __init__(self):
        self.calls = []
        self.comps = {"c1": {"id": "c1", "name": "rsa-generated", "providerId": "rsa-generated",
                             "config": {"priority": ["100"], "enabled": ["true"], "active": ["true"]}}}

    def __call__(self, method, url, headers, body):
        path = url.split("//", 1)[1].split("/", 1)[1]
        self.calls.append((method, path))
        if path.endswith("openid-connect/token"):
            assert b"grant_type=password" in body
            return 200, json.dumps({"access_token": "tkn"}).encode()
        assert headers["Authorization"] == "Bearer tkn"
        if method == "GET" and path == "admin/realms/staff":
            return 200, json.dumps({"id": "rid", "accessTokenLifespan": 300, "ssoSessionMaxLifespan": 28800, "extra": 1}).encode()
        if method == "GET" and path.startswith("admin/realms/staff/components?"):
            return 200, json.dumps(list(self.comps.values())).encode()
        if method == "GET" and path == "admin/realms/staff/keys":
            return 200, json.dumps({"keys": [{"providerId": "c1", "kid": "KID1", "type": "RSA", "use": "SIG"}]}).encode()
        if method == "POST" and path == "admin/realms/staff/components":
            c = json.loads(body)
            self.comps["c2"] = {"id": "c2", **c}
            return 201, b""
        if method == "GET" and path.startswith("admin/realms/staff/components/"):
            return 200, json.dumps(self.comps[path.rsplit("/", 1)[1]]).encode()
        if method == "PUT":
            self.comps[path.rsplit("/", 1)[1]] = json.loads(body)
            return 204, b""
        if method == "DELETE":
            self.comps.pop(path.rsplit("/", 1)[1])
            return 204, b""
        return 404, b""


def test_rest_backend_runs_the_same_add_step_as_kcadm():
    http = FakeKeycloak()
    realm = rot.RestRealm("http://kc:8080", "staff", "admin", "pw", http=http)
    out = []
    code = rot.execute("add", realm, apply=True, wait=None, grace=None, now=datetime(2026, 12, 3, tzinfo=timezone.utc),
                       out=out.append)
    assert code == 0
    created = http.comps["c2"]
    assert created["name"] == "rsa-20261203T000000Z" and created["config"]["priority"] == ["200"]
    assert created["providerType"] == rot.PROVIDER_TYPE and created["parentId"] == "rid"
    assert sum(1 for m, p in http.calls if p.endswith("openid-connect/token")) == 1  # one login per run


def test_rest_backend_update_keeps_the_rest_of_the_component_and_never_returns_keys():
    http = FakeKeycloak()
    realm = rot.RestRealm("http://kc:8080", "staff", "admin", "pw", http=http)
    p = realm.providers()[0]
    assert p.kid == "KID1" and p.state == "active"
    realm.update(p, "rsa-generated-passive-20261203T000000Z", enabled=True, active=False)
    c = http.comps["c1"]
    assert c["name"].endswith("passive-20261203T000000Z") and c["config"]["active"] == ["false"] and c["providerId"] == "rsa-generated"


def test_rest_backend_login_failure_is_a_rotation_error():
    realm = rot.RestRealm("http://kc", "staff", "admin", "bad", http=lambda *a: (401, b"{}"))
    with pytest.raises(rot.RotationError, match="admin login failed"):
        realm.settings()


# ---- O5: the CronJob ------------------------------------------------------------------------------------------------

CRON = ROOT / "services/loan-api/deploy/key-rotation/cronjob.yaml"


def test_rotation_cronjob_is_suspended_every_six_months_and_runs_the_add_step():
    cj = yaml.safe_load(CRON.read_text())
    assert cj["spec"]["suspend"] is True and cj["spec"]["concurrencyPolicy"] == "Forbid"
    minute, hour, dom, month, dow = cj["spec"]["schedule"].split()
    assert (dom, month, dow) == ("1", "1,7", "*")  # 1 January and 1 July
    assert "suspended" in CRON.read_text().lower().replace("SUSPENDED", "suspended")
    spec = cj["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    cmd = "\n".join(spec["containers"][0]["command"])
    assert "${ROTATION_STEP:-add}" in cmd and "--backend rest" in cmd and "staff customers" in cmd
    assert "service:signing-key-rotation" in cmd


def test_rotation_cronjob_holds_no_secret_value_in_env_and_mounts_read_only_files():
    cj = yaml.safe_load(CRON.read_text())
    spec = cj["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    c = spec["containers"][0]
    assert all("valueFrom" not in e for e in c["env"])
    assert all(e["value"].startswith("/etc/rotation/") for e in c["env"])
    mounts = {m["name"]: m for m in c["volumeMounts"]}
    assert mounts["admin"]["readOnly"] and mounts["audit"]["readOnly"]
    for v in spec["volumes"]:
        if "secret" in v:
            assert v["secret"]["defaultMode"] in (0o440, 0o400)
    assert spec["securityContext"]["runAsNonRoot"] and c["securityContext"]["readOnlyRootFilesystem"]
    assert spec["automountServiceAccountToken"] is False


def test_rotation_script_configmap_is_in_sync_with_the_script():
    assert render.main(["--check"]) == 0


def test_rotation_kustomization_lists_every_manifest():
    k = yaml.safe_load((ROOT / "services/loan-api/deploy/key-rotation/kustomization.yaml").read_text())
    for name in ("serviceaccount.yaml", "signing-key-rotation-script.yaml", "cronjob.yaml"):
        assert name in k["resources"] and (ROOT / "services/loan-api/deploy/key-rotation" / name).exists()


def test_master_realm_events_step_and_staff_realm_declare_admin_events():
    sh = (ROOT / "scripts/security/enable_master_admin_events.sh").read_text()
    assert "adminEventsEnabled=true" in sh and "adminEventsDetailsEnabled=true" in sh
    assert "for R in master customers staff" in sh and "realms/$R" in sh
    mk = (ROOT / "make/key-custody.mk").read_text()
    assert "k8s-keycloak-master-events" in mk and "k8s-key-backup" in mk and "k8s-signing-key-rotation" in mk
    for realm in ("staff", "customers"):
        r = json.loads((ROOT / f"platform/foundation/identity/realms/{realm}.json").read_text())
        assert r.get("adminEventsEnabled") is True, realm  # master is covered by the make step


# ---- O1: backup scripts (real openssl, fake kubectl) ------------------------------------------------------------------

def _openssl_ok():
    if not shutil.which("openssl") or not shutil.which("xxd"):
        return False
    r = subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-help"], capture_output=True)
    return r.returncode in (0, 1) and b"pbkdf2" in (r.stdout + r.stderr)


@pytest.mark.skipif(not _openssl_ok(), reason="openssl with -pbkdf2 and xxd needed")
def test_backup_restore_roundtrip_is_authenticated_and_leaks_nothing(tmp_path):
    import base64

    keks, hmac = "k2:" + "A" * 43 + ",k1:" + "B" * 43, "h2:" + "C" * 43 + ",h1:" + "D" * 43
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "kubectl"
    fake.write_text('#!/usr/bin/env bash\n'
                    'case "$*" in\n'
                    f'  *APP_PII_KEKS*) printf %s {base64.b64encode(keks.encode()).decode()} ;;\n'
                    f'  *APP_PII_HMAC_KEY*) printf %s {base64.b64encode(hmac.encode()).decode()} ;;\n'
                    '  *) exit 1 ;;\nesac\n')
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    priv, pub = tmp_path / "priv.pem", tmp_path / "pub.pem"
    subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(priv)],
                   check=True, capture_output=True)
    subprocess.run(["openssl", "pkey", "-in", str(priv), "-pubout", "-out", str(pub)], check=True)
    extra = tmp_path / "enc.yaml"
    extra.write_text("secret-extra")
    out = tmp_path / "keys.crskeys"
    r = subprocess.run(["bash", str(ROOT / "scripts/security/backup_keys.sh"), "--recipient", str(pub), "--out", str(out),
                        "--extra", f"ENCRYPTION_CONFIG={extra}", "--no-audit"], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    everything = r.stdout + r.stderr
    for secret in ("A" * 43, "B" * 43, "C" * 43, "D" * 43, "secret-extra"):
        assert secret not in everything and secret not in out.read_text()
    assert oct(out.stat().st_mode & 0o777) == "0o600"
    manifest = json.loads(Path(str(out) + ".manifest.json").read_text())
    assert manifest["kek_ids"] == "k1,k2" and manifest["hmac_ids"] == "h1,h2"
    import hashlib

    assert manifest["ciphertext_sha256"] == hashlib.sha256(out.read_bytes()).hexdigest()
    assert oct(Path(str(out) + ".manifest.json").stat().st_mode & 0o777) == "0o600"
    # refuses to overwrite and refuses a private key as recipient
    again = subprocess.run(["bash", str(ROOT / "scripts/security/backup_keys.sh"), "--recipient", str(pub), "--out", str(out)],
                           env=env, capture_output=True, text=True)
    assert again.returncode != 0
    wrong = subprocess.run(["bash", str(ROOT / "scripts/security/backup_keys.sh"), "--recipient", str(priv), "--out",
                            str(tmp_path / "x"), "--no-audit"], env=env, capture_output=True, text=True)
    assert wrong.returncode != 0

    restored = tmp_path / "restored"
    r = subprocess.run(["bash", str(ROOT / "scripts/security/restore_keys.sh"), "--in", str(out), "--private-key", str(priv),
                        "--out", str(restored)], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert (restored / "APP_PII_KEKS").read_text() == keks and (restored / "APP_PII_HMAC_KEY").read_text() == hmac
    assert (restored / "ENCRYPTION_CONFIG").read_text() == "secret-extra"
    assert oct((restored / "APP_PII_KEKS").stat().st_mode & 0o777) == "0o600"

    # tampering is detected before anything is decrypted
    lines = out.read_text().splitlines()
    i = next(n for n, line in enumerate(lines) if line.startswith("ciphertext: "))
    body = lines[i][len("ciphertext: "):]
    lines[i] = "ciphertext: " + ("A" if body[0] != "A" else "B") + body[1:]
    bad = tmp_path / "bad.crskeys"
    bad.write_text("\n".join(lines) + "\n")
    t = subprocess.run(["bash", str(ROOT / "scripts/security/restore_keys.sh"), "--in", str(bad), "--private-key", str(priv),
                        "--out", str(tmp_path / "r2")], env=env, capture_output=True, text=True)
    assert t.returncode != 0 and "MAC mismatch" in t.stderr and not (tmp_path / "r2").exists()


def test_security_scripts_never_echo_key_values():
    for name in ("backup_keys.sh", "restore_keys.sh", "restore_drill.sh", "copy_rotation_admin_secret.sh"):
        text = (ROOT / "scripts/security" / name).read_text()
        assert "set -x" not in text and "xtrace" not in text, name
        assert "umask 077" in text or name == "copy_rotation_admin_secret.sh", name
    drill = (ROOT / "scripts/security/restore_drill.sh").read_text()
    assert "drill_private.pem" in drill and "rm -rf \"$W\"" in drill  # throwaway pair is removed
