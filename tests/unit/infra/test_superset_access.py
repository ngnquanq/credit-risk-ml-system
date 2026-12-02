"""Roles: who sees which dashboard, and that nobody but Admin gets SQL Lab or editing rights."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SUPERSET = ROOT / "platform/analytics/superset"
sys.path.insert(0, str(SUPERSET))

from crs_bi import access  # noqa: E402
from crs_bi.dashboards import ALL  # noqa: E402


def test_role_to_dashboard_mapping():
    assert access.role_dashboards("CRS Ops") == ["operations"]
    assert access.role_dashboards("CRS Risk") == ["governance", "model_stability", "operations", "risk_policy"]
    assert access.role_dashboards("CRS Model") == ["governance", "model_stability"]
    assert access.role_dashboards("CRS Audit") == ["governance"]


def test_keycloak_roles_map_to_superset_roles():
    m = access.KEYCLOAK_TO_SUPERSET
    assert m == {"underwriter": ["CRS Ops"], "senior_underwriter": ["CRS Ops"], "risk_manager": ["CRS Risk"],
                 "model_owner": ["CRS Model"], "auditor": ["CRS Audit"], "admin": ["Admin"]}
    assert "loan_officer" not in m


def test_each_role_reads_only_its_datasets():
    assert "mart_final_score_daily" not in access.role_datasets("CRS Ops")
    assert "sign_offs" not in access.role_datasets("CRS Ops")
    assert set(access.role_datasets("CRS Audit")) <= set(access.role_datasets("CRS Model"))
    assert "submission_hourly" not in access.role_datasets("CRS Audit")


def test_no_sql_lab_or_edit_rights_for_crs_roles():
    granted = [f"{p} on {v}" for p, v in access.VIEWER_PERMISSIONS]
    for text in granted:
        for bad in access.FORBIDDEN_FRAGMENTS:
            exact = " on " in bad  # "can write on Dataset" names one permission; the others are fragments
            hit = text.lower() == bad.lower() if exact else bad.lower() in text.lower()
            assert not hit, f"{text} grants {bad}"
    assert all(v != "SQLLab" for _, v in access.VIEWER_PERMISSIONS)


def test_the_database_connections_are_hidden_from_sql_lab():
    text = (SUPERSET / "crs_bi/apply/common.py").read_text()
    assert "expose_in_sqllab = False" in text and "allow_dml = False" in text


def test_dashboard_roles_are_crs_roles_and_a_default_role_has_nothing():
    for d in ALL:
        assert set(d.roles) <= set(access.CRS_ROLES)
    assert access.NO_ACCESS_ROLE not in access.CRS_ROLES


def test_branch_rls_is_prepared_but_applies_to_nobody():
    assert access.RLS_BRANCH["roles"] == []


def test_staff_realm_has_the_superset_client_and_model_owner_role():
    realm = json.loads((ROOT / "platform/foundation/identity/realms/staff.json").read_text())
    assert "model_owner" in [r["name"] for r in realm["roles"]["realm"]]
    client = next(c for c in realm["clients"] if c["clientId"] == "superset")
    assert client["secret"] == "${SUPERSET_CLIENT_SECRET}"
    assert client["publicClient"] is False and client["directAccessGrantsEnabled"] is False
    assert client["attributes"]["pkce.code.challenge.method"] == "S256"
    assert client["attributes"]["minimum.acr.value"] == "mfa"
    mapper = client["protocolMappers"][0]["config"]
    assert mapper["claim.name"] == "roles" and mapper["userinfo.token.claim"] == "true"
    assert "SUPERSET_CLIENT_SECRET" in (ROOT / ".env.example").read_text()
