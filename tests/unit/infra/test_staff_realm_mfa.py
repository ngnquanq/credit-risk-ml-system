"""Staff realm: level 1 is the password, level 2 is the OTP form, and the browser flow is bound to that flow."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
REALM = json.loads((ROOT / "platform/foundation/identity/realms/staff.json").read_text())
FLOWS = {f["alias"]: f for f in REALM["authenticationFlows"]}
CONFIGS = {c["alias"]: c["config"] for c in REALM["authenticatorConfig"]}


def _level(n):
    return FLOWS[f"browser-loa-level-{n}"]["authenticationExecutions"]


def test_browser_flow_is_the_level_of_authentication_flow():
    assert REALM["browserFlow"] == "browser-loa"
    assert FLOWS["browser-loa"]["topLevel"] is True
    subflows = [e["flowAlias"] for e in FLOWS["browser-loa-forms"]["authenticationExecutions"]]
    assert subflows == ["browser-loa-level-1", "browser-loa-level-2"]


def test_level_1_is_the_password_form_guarded_by_loa_1():
    first, second = _level(1)
    assert first["authenticator"] == "conditional-level-of-authentication"
    assert CONFIGS[first["authenticatorConfig"]]["loa-condition-level"] == "1"
    assert second["authenticator"] == "auth-username-password-form" and second["requirement"] == "REQUIRED"


def test_level_2_guards_a_required_otp_form():
    first, second = _level(2)
    assert first["authenticator"] == "conditional-level-of-authentication"
    assert CONFIGS[first["authenticatorConfig"]]["loa-condition-level"] == "2"
    assert second["authenticator"] == "auth-otp-form" and second["requirement"] == "REQUIRED"
    assert all(FLOWS[f"browser-loa-level-{n}"]["authenticationExecutions"][0]["requirement"] == "REQUIRED" for n in (1, 2))


def test_acr_map_and_clients_still_require_mfa():
    assert json.loads(REALM["attributes"]["acr.loa.map"]) == {"mfa": 2}
    for client in REALM["clients"]:
        if client.get("standardFlowEnabled"):
            assert client["attributes"]["minimum.acr.value"] == "mfa"
    assert any(a["alias"] == "CONFIGURE_TOTP" and a["defaultAction"] for a in REALM["requiredActions"])
