"""Password policy of the two realms (W6, SP 800-63B-4) and the blocklist it points at."""

import hashlib
import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
IDENTITY = ROOT / "platform/foundation/identity"
BLOCKLIST_SHA256 = "d9a018818f2357ac34c0534bdfd67826811859ae858bfd6398559085c7f4e925"


def _policy(realm: str) -> dict[str, str]:
    text = json.loads((IDENTITY / "realms" / f"{realm}.json").read_text())["passwordPolicy"]
    out = {}
    for part in text.split(" and "):
        name, _, arg = part.strip().partition("(")
        out[name] = arg.rstrip(")")
    return out


def test_customers_need_15_characters_allow_64_and_refuse_common_passwords():
    policy = _policy("customers")
    assert int(policy["length"]) == 15 and int(policy["maxLength"]) == 64
    assert {"notUsername", "notEmail"} <= policy.keys()
    assert policy["passwordBlacklist"] == "common-passwords.txt"


def test_staff_keep_12_characters_with_mfa_allow_64_and_refuse_common_passwords():
    policy = _policy("staff")
    assert int(policy["length"]) == 12 and int(policy["maxLength"]) == 64
    assert int(policy["passwordHistory"]) == 5 and "notUsername" in policy
    assert policy["passwordBlacklist"] == "common-passwords.txt"


def test_no_composition_or_expiry_rules():
    """SP 800-63B-4: no composition rules and no periodic change."""
    banned = {"upperCase", "lowerCase", "digits", "specialChars", "forceExpiredPasswordChange", "regexPattern"}
    for realm in ("customers", "staff"):
        assert not banned & _policy(realm).keys(), realm


def test_staff_otp_stays_a_default_required_action():
    staff = json.loads((IDENTITY / "realms" / "staff.json").read_text())
    assert next(a for a in staff["requiredActions"] if a["alias"] == "CONFIGURE_TOTP")["defaultAction"] is True


def test_blocklist_file_is_the_pinned_one():
    path = IDENTITY / "password-blocklist" / "common-passwords.txt"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == BLOCKLIST_SHA256
    assert BLOCKLIST_SHA256 in (IDENTITY / "password-blocklist" / "README.md").read_text()


def test_keycloak_mounts_the_blocklist_where_keycloak_looks_for_it():
    sts = next(d for d in yaml.safe_load_all((IDENTITY / "02-keycloak.yaml").read_text()) if d and d["kind"] == "StatefulSet")
    container = sts["spec"]["template"]["spec"]["containers"][0]
    mount = next(m for m in container["volumeMounts"] if m["name"] == "password-blocklist")
    assert mount["mountPath"] == "/opt/keycloak/data/password-blacklists" and mount["readOnly"] is True
    volume = next(v for v in sts["spec"]["template"]["spec"]["volumes"] if v["name"] == "password-blocklist")
    assert volume["configMap"]["name"] == "keycloak-password-blocklist"
    assert "keycloak-password-blocklist" in (ROOT / "make/security.mk").read_text()


def test_apply_script_defaults_to_dry_run():
    text = (ROOT / "scripts/ops/apply_password_policy.sh").read_text()
    assert "mode=dry-run" in text and "--apply" in text
