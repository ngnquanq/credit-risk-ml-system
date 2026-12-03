#!/usr/bin/env python3
"""LAB ONLY. Prove Superset's Keycloak SSO by role (ADR-0012/0013): for each staff role, a throwaway user signs in to
Superset through the real browser flow (Superset -> Keycloak password form -> OTP form -> back to Superset), then the
script records which dashboards that session can open and whether SQL Lab is refused. The users are deleted at the end.

Standard library only; reuses the Keycloak admin client, TOTP and form parsing of simulate_reviews.py. Passwords and
OTP secrets live only in memory; nothing secret is printed. Output: one JSON line per role, then a summary line.

  AUTH_HOST_IP=<ingress ip> KEYCLOAK_CA_FILE=<ca.crt> python3 scripts/lab/superset_role_check.py
Env: KEYCLOAK_URL (https://auth.credit.local), SUPERSET_URL (http://127.0.0.1:18088), ADMIN_ENV_FILE (~/crs-lab.env).
"""

import base64
import http.cookiejar
import json
import os
import secrets
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import simulate_reviews as sim  # noqa: E402

KEYCLOAK_URL = os.environ.get("KEYCLOAK_URL", "https://auth.credit.local").rstrip("/")
SUPERSET_URL = os.environ.get("SUPERSET_URL", "http://127.0.0.1:18088").rstrip("/")
ROLES = ("underwriter", "senior_underwriter", "risk_manager", "model_owner", "auditor", None)
EXPECTED = {  # ADR-0013 / crs_bi/access.py
    "underwriter": {"crs-credit-operations"},
    "senior_underwriter": {"crs-credit-operations"},
    "risk_manager": {"crs-credit-operations", "crs-risk-policy", "crs-model-stability", "crs-governance"},
    "model_owner": {"crs-model-stability", "crs-governance"},
    "auditor": {"crs-governance"},
    None: set(),
}


def pin_host(url: str, ip: str) -> None:
    """Resolve the auth host to the ingress address inside this process (no /etc/hosts edit, no sudo)."""
    host = urllib.parse.urlsplit(url).hostname
    real = socket.getaddrinfo

    def getaddrinfo(name, *args, **kwargs):
        return real(ip if name == host else name, *args, **kwargs)

    socket.getaddrinfo = getaddrinfo


class Browser:
    """A cookie jar and no automatic redirects, so every hop is checked."""

    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar), sim.NoRedirect())

    def get(self, url: str):
        try:
            with self.opener.open(urllib.request.Request(url), timeout=30) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as err:
            return err.code, err.headers, err.read()


def create_user(kc, token, username, role):
    password = secrets.token_urlsafe(24)
    otp_secret = base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
    old = kc.find_user(token, username)
    if old:
        kc.admin(token, "DELETE", f"/users/{old['id']}")
    status, _, _ = kc.admin(token, "POST", "/users", {
        "username": username, "enabled": True, "emailVerified": True, "email": f"{username}@lab.invalid",
        "firstName": "Lab", "lastName": "BI",
        "credentials": [
            {"type": "password", "value": password, "temporary": False},
            {"type": "otp", "secretData": json.dumps({"value": otp_secret}),
             "credentialData": json.dumps({"subType": "totp", "digits": 6, "period": 30, "algorithm": "HmacSHA1",
                                           "secretEncoding": "BASE32"})}]})
    if status != 201:
        raise SystemExit(f"user creation failed for {username}: HTTP {status}")
    user = kc.find_user(token, username)
    kc.admin(token, "PUT", f"/users/{user['id']}", {**user, "requiredActions": []})
    if role:
        _, _, role_obj = kc.admin(token, "GET", f"/roles/{role}")
        kc.admin(token, "POST", f"/users/{user['id']}/role-mappings/realm", [role_obj])
    return user["id"], password, otp_secret


def sign_in(kc, browser, username, password, otp_secret):
    """Superset /login/keycloak -> Keycloak forms -> Superset /oauth-authorized/keycloak. Returns the final status."""
    status, headers, _ = browser.get(f"{SUPERSET_URL}/login/keycloak")
    location = headers.get("Location", "")
    if status not in (302, 303) or not location.startswith(KEYCLOAK_URL):
        return f"no redirect to Keycloak (HTTP {status})"
    status, headers, body = kc.request("GET", location)
    submitted = set()
    for _ in range(10):
        location = headers.get("Location", "")
        if status in (301, 302, 303, 307) and location.startswith(SUPERSET_URL):
            status, headers, _ = browser.get(location)  # Superset exchanges the code (PKCE) and checks acr
            return "signed_in" if status in (302, 303) and "/login" not in headers.get("Location", "") else \
                f"refused by Superset (HTTP {status} -> {headers.get('Location', '')})"
        if status in (301, 302, 303, 307):
            status, headers, body = kc.request("GET", urllib.parse.urljoin(KEYCLOAK_URL + "/", location))
            continue
        form = sim.form_of(body.decode("utf-8", "replace"))
        if status != 200 or form is None:
            return f"stopped at Keycloak HTTP {status}"
        action, fields = form
        kind = "otp" if "otp" in fields else "password" if "password" in fields else ""
        if not kind or kind in submitted:
            return f"refused at the {kind or 'unknown'} form"
        submitted.add(kind)
        if kind == "otp":
            fields["otp"] = kc.fresh_code(otp_secret)
        else:
            fields.update({"username": username, "password": password})
        status, headers, body = kc.post_form(urllib.parse.urljoin(KEYCLOAK_URL + "/", action), fields)
    return "sign-in did not finish"


def visible_dashboards(browser):
    query = urllib.parse.quote("(page_size:100)")
    status, _, body = browser.get(f"{SUPERSET_URL}/api/v1/dashboard/?q={query}")
    if status != 200:
        return None
    return sorted(d.get("slug") or str(d.get("id")) for d in json.loads(body).get("result", []))


def sql_lab(browser):
    status, headers, _ = browser.get(f"{SUPERSET_URL}/sqllab/")
    location = headers.get("Location", "")
    if status == 200:
        return "open"
    return f"refused (HTTP {status}{' -> ' + urllib.parse.urlsplit(location).path if location else ''})"


def main() -> int:
    ip = os.environ.get("AUTH_HOST_IP")
    if ip:
        pin_host(KEYCLOAK_URL, ip)
    kc = sim.Keycloak(KEYCLOAK_URL, os.environ.get("KEYCLOAK_CA_FILE"))
    token = kc.admin_token(*sim.admin_credentials(os.environ.get("ADMIN_ENV_FILE", "~/crs-lab.env")))
    created, results = [], []
    try:
        for role in ROLES:
            username = f"lab-bi-{role or 'norole'}".replace("_", "-")
            # A fresh admin token per role: each sign-in can wait for a new 30 s OTP window and outlive the token.
            token = kc.admin_token(*sim.admin_credentials(os.environ.get("ADMIN_ENV_FILE", "~/crs-lab.env")))
            user_id, password, otp_secret = create_user(kc, token, username, role)
            created.append(user_id)
            browser = Browser()
            outcome = sign_in(sim.Keycloak(KEYCLOAK_URL, os.environ.get("KEYCLOAK_CA_FILE")), browser,
                              username, password, otp_secret)
            seen = visible_dashboards(browser) if outcome == "signed_in" else None
            crs = sorted(s for s in (seen or []) if s.startswith("crs-"))
            row = {"role": role or "no BI role", "sign_in": outcome, "dashboards": crs,
                   "sql_lab": sql_lab(browser) if outcome == "signed_in" else "n/a",
                   "as_expected": outcome == "signed_in" and set(crs) == EXPECTED[role]
                   if role else outcome != "signed_in" or not crs}
            results.append(row)
            print(json.dumps(row))
    finally:
        token = kc.admin_token(*sim.admin_credentials(os.environ.get("ADMIN_ENV_FILE", "~/crs-lab.env")))
        for user_id in created:
            kc.admin(token, "DELETE", f"/users/{user_id}")
    print(json.dumps({"roles_checked": len(results), "all_as_expected": all(r["as_expected"] for r in results),
                      "throwaway_users_deleted": len(created)}))
    return 0 if all(r["as_expected"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
