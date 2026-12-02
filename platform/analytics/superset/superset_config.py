"""Superset settings for the CRS Lending BI lab. Secrets come from the environment only, never from this file."""

import os

from flask_appbuilder.security.manager import AUTH_DB, AUTH_OAUTH

from crs_bi import palette
from crs_bi.access import KEYCLOAK_TO_SUPERSET, NO_ACCESS_ROLE

SECRET_KEY = os.environ["SUPERSET_SECRET_KEY"]
SQLALCHEMY_DATABASE_URI = "sqlite:////app/superset_home/superset.db"
RECAPTCHA_PUBLIC_KEY = ""
WTF_CSRF_ENABLED = True
PUBLIC_ROLE_LIKE = None
TALISMAN_ENABLED = False  # the lab listener is loopback behind an SSH tunnel; a shared deployment terminates TLS first

FEATURE_FLAGS = {"DASHBOARD_RBAC": True, "ENABLE_TEMPLATE_PROCESSING": True, "DASHBOARD_NATIVE_FILTERS": True,
                 "DASHBOARD_CROSS_FILTERS": False}
HTML_SANITIZATION = True
# Our markdown and handlebars tiles are code-reviewed templates (crs_bi), not user HTML: keep sanitizing, but let them
# carry class names (the dashboard CSS styles them), the progress bars of the review queue and the inline logo SVG.
HTML_SANITIZATION_SCHEMA_EXTENSIONS = {
    "attributes": {"*": ["className"], "progress": ["max", "value"], "svg": ["width", "height", "viewBox"],
                   "rect": ["width", "height", "rx", "fill"],
                   "path": ["d", "stroke", "strokeWidth", "fill", "strokeLinecap", "strokeLinejoin"]},
    "tagNames": ["progress", "svg", "rect", "path"],
}
SQLLAB_BACKEND_PERSISTENCE = False

EXTRA_CATEGORICAL_COLOR_SCHEMES = [
    {"id": palette.SCHEME_ID, "label": palette.SCHEME_LABEL, "colors": palette.SCHEME_COLORS},
]
THEME_DEFAULT = {"token": {"fontFamily": "Inter, system-ui, -apple-system, 'Segoe UI', sans-serif",
                           "colorPrimary": palette.INK, "colorError": palette.REJECTED,
                           "colorWarning": palette.INVESTIGATE, "borderRadius": 10}}

# ---- Authentication: Keycloak realm "staff" (OIDC discovery, PKCE, MFA), roles synced at every login.
# CRS_AUTH_MODE=break-glass switches to the local login form for the Admin account (see README).
KEYCLOAK_ISSUER = os.environ.get("CRS_OIDC_ISSUER", "")  # e.g. https://auth.example/realms/staff
BREAK_GLASS = os.environ.get("CRS_AUTH_MODE") == "break-glass" or not KEYCLOAK_ISSUER

AUTH_TYPE = AUTH_DB if BREAK_GLASS else AUTH_OAUTH
if not BREAK_GLASS:
    OAUTH_PROVIDERS = [{
        "name": "keycloak",
        "icon": "fa-key",
        "token_key": "access_token",
        "remote_app": {
            "client_id": os.environ.get("CRS_OIDC_CLIENT_ID", "superset"),
            "client_secret": os.environ["CRS_OIDC_CLIENT_SECRET"],
            "server_metadata_url": f"{KEYCLOAK_ISSUER}/.well-known/openid-configuration",
            "api_base_url": f"{KEYCLOAK_ISSUER}/protocol/openid-connect",
            "client_kwargs": {"scope": "openid profile email", "code_challenge_method": "S256"},
        },
    }]

AUTH_USER_REGISTRATION = True
AUTH_USER_REGISTRATION_ROLE = NO_ACCESS_ROLE
AUTH_ROLES_SYNC_AT_LOGIN = True
AUTH_ROLES_MAPPING = KEYCLOAK_TO_SUPERSET
REQUIRED_ACR = os.environ.get("CRS_REQUIRED_ACR", "mfa")


def _claims(jwt_token):
    import base64
    import json

    payload = jwt_token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


if not BREAK_GLASS:
    from superset.security import SupersetSecurityManager

    class CrsSecurityManager(SupersetSecurityManager):
        """Keycloak user info plus two checks FAB does not make: the token carries the MFA acr, and realm roles
        arrive in the `roles` claim. The tokens come straight from the token endpoint over the back channel."""

        def oauth_user_info(self, provider, response=None):
            if provider != "keycloak":
                return {}
            claims = _claims(response["id_token"]) if response.get("id_token") else {}
            if claims.get("acr") != REQUIRED_ACR:
                return None  # FAB rejects the login
            me = self.oauth_remotes[provider].get("userinfo").json()
            roles = me.get("roles") or claims.get("roles") or []
            return {"username": me.get("preferred_username"), "first_name": me.get("given_name", ""),
                    "last_name": me.get("family_name", ""), "email": me.get("email", ""), "role_keys": roles}

    CUSTOM_SECURITY_MANAGER = CrsSecurityManager
