"""Superset settings: OIDC with PKCE and MFA, secrets from the environment only, CSS tokens match the brief."""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SUPERSET = ROOT / "platform/analytics/superset"
sys.path.insert(0, str(SUPERSET))

from crs_bi import palette  # noqa: E402

CONFIG = (SUPERSET / "superset_config.py").read_text()
CSS = (SUPERSET / "dashboard.css").read_text()


def test_oauth_settings_read_secrets_from_the_environment_only():
    assert 'os.environ["CRS_OIDC_CLIENT_SECRET"]' in CONFIG and 'os.environ["SUPERSET_SECRET_KEY"]' in CONFIG
    for line in CONFIG.splitlines():
        m = re.match(r'\s*"?(client_secret|SECRET_KEY|password)"?\s*[:=]\s*(.+)', line)
        if m:
            assert "os.environ" in m.group(2), line
    assert not re.search(r"['\"][0-9a-fA-F]{32,}['\"]", CONFIG)


def test_oidc_discovery_pkce_mfa_and_role_sync():
    assert "server_metadata_url" in CONFIG and ".well-known/openid-configuration" in CONFIG
    assert '"code_challenge_method": "S256"' in CONFIG
    assert 'CRS_REQUIRED_ACR", "mfa"' in CONFIG and 'claims.get("acr") != REQUIRED_ACR' in CONFIG
    assert "AUTH_ROLES_SYNC_AT_LOGIN = True" in CONFIG and "AUTH_ROLES_MAPPING = KEYCLOAK_TO_SUPERSET" in CONFIG
    assert "PUBLIC_ROLE_LIKE = None" in CONFIG and "DASHBOARD_RBAC" in CONFIG


def test_break_glass_password_stays_in_a_private_file():
    script = (SUPERSET / "start-lab.sh").read_text()
    assert "umask 077" in script and "install -d -m 700" in script and "--break-glass" in script
    # The OIDC client secret comes from the synced cluster Secret and is copied into the same private file by
    # ensure-sso-client.sh (never generated, never echoed).
    ensure = (SUPERSET / "ensure-sso-client.sh").read_text()
    assert "umask 077" in ensure and "install -m 600" in ensure and "CRS_OIDC_CLIENT_SECRET=%s" in ensure
    assert "echo \"$secret\"" not in ensure and "openssl rand" not in ensure
    assert "ensure-sso-client.sh" in script


def test_start_lab_no_longer_defines_the_reporting_views():
    script = (SUPERSET / "start-lab.sh").read_text()
    assert "CREATE OR REPLACE VIEW" not in script and "apply_reporting_migrations.sh" in script
    assert "GRANT SELECT ON model_monitoring.$t" in script


def test_css_tokens_match_the_brief():
    tokens = {
        "--crs-ground": palette.GROUND, "--crs-card": palette.CARD, "--crs-ink": palette.INK,
        "--crs-label": palette.LABEL, "--crs-rule": palette.RULE, "--crs-approved": palette.APPROVED,
        "--crs-manual-review": palette.MANUAL_REVIEW, "--crs-rejected": palette.REJECTED,
        "--crs-investigate": palette.INVESTIGATE,
        "--crs-chip-stable-bg": palette.CHIP_STABLE[0], "--crs-chip-stable-fg": palette.CHIP_STABLE[1],
        "--crs-chip-investigate-bg": palette.CHIP_INVESTIGATE[0], "--crs-chip-investigate-fg": palette.CHIP_INVESTIGATE[1],
        "--crs-chip-alert-bg": palette.CHIP_ALERT[0], "--crs-chip-alert-fg": palette.CHIP_ALERT[1],
    }
    for name, value in tokens.items():
        assert re.search(rf"{name}:\s*{value};", CSS, re.I), name
    assert palette.SCHEME_COLORS == ["#111111", "#A1A1AA", "#C8102E", "#B45309"]
    assert "--crs-radius: 14px" in CSS and "font-size: 26px; font-weight: 700" in CSS
    assert re.search(r"\.dashboard-content table \{ font-size: 13px; \}", CSS)


def test_inter_is_bundled_and_nothing_loads_from_the_internet():
    assert "googleapis" not in CSS and "http://" not in CSS and "https://" not in CSS
    for w in (400, 500, 600, 700):
        assert f"inter-latin-{w}-normal.woff2" in CSS
        assert (SUPERSET / f"fonts/inter-latin-{w}-normal.woff2").stat().st_size > 10_000
    assert "COPY fonts/*.woff2" in (SUPERSET / "Dockerfile").read_text()


def test_make_targets_exist():
    mk = (ROOT / "make/bi.mk").read_text()
    for target in ("bi-up", "bi-provision", "bi-down", "bi-status"):
        assert re.search(rf"^{target}:", mk, re.M)


def test_userinfo_resolves_under_the_openid_connect_path():
    # authlib resolves "userinfo" with urljoin: without the trailing slash it would ask .../protocol/userinfo (404)
    from urllib.parse import urljoin

    line = next(l for l in CONFIG.splitlines() if '"api_base_url"' in l)
    assert line.rstrip().endswith('/protocol/openid-connect/",')
    assert urljoin("https://auth.example/realms/staff/protocol/openid-connect/", "userinfo").endswith(
        "/protocol/openid-connect/userinfo")
