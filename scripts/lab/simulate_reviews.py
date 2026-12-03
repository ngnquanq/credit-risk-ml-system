#!/usr/bin/env python3
"""LAB ONLY. Simulate an underwriter deciding the manual-review queue through the real Keycloak sign-in and Loan API.

Standard library only. Prints counts, never a password, secret, token or code.

  --setup     create the throwaway underwriter in realm "staff" through the Keycloak admin API, with a generated
              password and a TOTP credential; the password and the OTP secret go to a mode-600 file (--user-file)
  (default)   sign in through the browser flow (login form, then the OTP form), then claim and decide referrals
  --teardown  delete the user and the file

Sign-in. The authorization-code flow with PKCE against the client staff-portal, exactly as the staff portal does it:
the login form, the OTP form (RFC 6238 code computed from the secret in the file), then the code is read from the
redirect and exchanged with the client secret. No acr is sent or forged; the client's default acr (mfa) and the
authentication flow decide what the token says. The token is renewed with its refresh token.

Decisions. The lean of a referral is the model's side of the middle of its decision bands: a score below
(approve_below + reject_above) / 2 leans approve, at or above leans reject (the score is a probability of default,
higher is riskier, unless score_orientation says higher is better, which flips it); no score or no bands is
unscored. Of the cases that lean reject, --against-lean-approve are approved; of those that lean approve,
--against-lean-reject are rejected; every other scored case follows the lean. An unscored case is approved when its
requested credit is at most --unscored-credit-limit and rejected above it. Reason codes are the staff portal's
catalog (INCOME_VERIFIED for an approval, AFFORDABILITY_NOT_SHOWN or BRANCH_CONCERN for a rejection), never "other".

Idempotent: a decided case leaves the queue, so a second run only sees what is left; decisions the API refuses (403
separation of duties or branch, 404, 409 lease taken) are counted and skipped.

Environment (flags override): KEYCLOAK_URL (https://auth.credit.local), KEYCLOAK_CA_FILE (CA bundle for that URL),
STAFF_REDIRECT_URI (https://staff.credit.local/auth/callback, only parsed, never fetched), STAFF_PORTAL_CLIENT_SECRET or
STAFF_PORTAL_SECRET_FILE, API_URL (http://127.0.0.1:18000), ADMIN_ENV_FILE (~/crs-lab.env, mode 600, holding
KEYCLOAK_ADMIN_PASSWORD or KC_BOOTSTRAP_ADMIN_PASSWORD and optionally KC_BOOTSTRAP_ADMIN_USERNAME).

  python3 scripts/lab/simulate_reviews.py --setup
  python3 scripts/lab/simulate_reviews.py --max 500 --seed 7
  python3 scripts/lab/simulate_reviews.py --max 500 --reason score_band   # only referrals the model scored
  python3 scripts/lab/simulate_reviews.py --teardown
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import html
import http.client
import http.cookiejar
import json
import os
import random
import re
import secrets
import ssl
import stat
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

REALM = "staff"
CLIENT_ID = "staff-portal"
USERNAME = "lab-sim-underwriter"
APPROVE_CODE = "INCOME_VERIFIED"
REJECT_CODES = ("AFFORDABILITY_NOT_SHOWN", "BRANCH_CONCERN")
REASON_TEXT = {
    "INCOME_VERIFIED": "Income confirmed from the submitted documents (lab simulation).",
    "AFFORDABILITY_NOT_SHOWN": "Affordability is not demonstrated by the documents (lab simulation).",
    "BRANCH_CONCERN": "The branch raised a concern about the file (lab simulation).",
}
HIGHER_IS_BETTER = re.compile(r"higher.*(better|safer|good)|(lower|smaller).*(riskier|worse|bad)", re.I)


# ---------------------------------------------------------------------------
# Pure functions (unit tested)
# ---------------------------------------------------------------------------
def queue_url(reasons: list[str] | None) -> str:
    """The review queue request: the API filters by reason code before its limit, so a scored referral is reachable."""
    return "/api/v1/reviews?limit=200" + "".join(f"&reason={urllib.parse.quote(r)}" for r in reasons or [])


def totp(secret_b32: str, at: float | None = None, digits: int = 6, period: int = 30, algorithm: str = "sha1") -> str:
    """RFC 6238 time-based one-time password (HMAC-SHA1 by default, the realm's otpPolicy)."""
    key = base64.b32decode(secret_b32.replace(" ", "").upper() + "=" * (-len(secret_b32.replace(" ", "")) % 8))
    counter = struct.pack(">Q", int((time.time() if at is None else at) // period))
    mac = hmac.new(key, counter, getattr(hashlib, algorithm)).digest()
    offset = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[offset:offset + 4])[0] & 0x7FFFFFFF) % 10 ** digits
    return str(code).zfill(digits)


def lean(score, bands, orientation=None) -> str:
    """approve | reject | unscored: the score against the middle of the decision bands."""
    try:
        score = float(score)
        middle = (float(bands["approve_below"]) + float(bands["reject_above"])) / 2
    except (TypeError, ValueError, KeyError):
        return "unscored"
    if score != score:  # NaN
        return "unscored"
    higher_is_better = bool(orientation and HIGHER_IS_BETTER.search(str(orientation)))
    leans_approve = score > middle if higher_is_better else score < middle
    if score == middle:
        leans_approve = False
    return "approve" if leans_approve else "reject"


def choose(case_lean: str, amt_credit, rng: random.Random, against_approve: float, against_reject: float,
           unscored_credit_limit: float) -> tuple[str, str, str]:
    """(outcome, reason_code, kind) for one referral; kind is with_lean, approved_against_lean, rejected_against_lean
    or unscored_rule."""
    if case_lean == "unscored":
        try:
            affordable = float(amt_credit) <= unscored_credit_limit
        except (TypeError, ValueError):
            affordable = False
        if affordable:
            return "approved", APPROVE_CODE, "unscored_rule"
        return "rejected", "AFFORDABILITY_NOT_SHOWN", "unscored_rule"
    roll = rng.random()
    if case_lean == "reject" and roll < against_approve:
        return "approved", APPROVE_CODE, "approved_against_lean"
    if case_lean == "approve" and roll < against_reject:
        return "rejected", "BRANCH_CONCERN", "rejected_against_lean"
    if case_lean == "approve":
        return "approved", APPROVE_CODE, "with_lean"
    return "rejected", REJECT_CODES[0 if rng.random() < 0.8 else 1], "with_lean"


def form_of(page: str) -> tuple[str, dict[str, str]] | None:
    """(action, fields) of the first <form> in a Keycloak page: hidden and prefilled inputs, action unescaped."""
    match = re.search(r"<form\b[^>]*>", page, re.I)
    if not match:
        return None
    action = re.search(r'action="([^"]*)"', match.group(0), re.I)
    fields: dict[str, str] = {}
    for tag in re.findall(r"<input\b[^>]*>", page[match.end():], re.I):
        name = re.search(r'name="([^"]*)"', tag, re.I)
        if not name:
            continue
        value = re.search(r'value="([^"]*)"', tag, re.I)
        fields.setdefault(html.unescape(name.group(1)), html.unescape(value.group(1)) if value else "")
    return (html.unescape(action.group(1)) if action else ""), fields


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------
def read_env_file(path: str) -> dict[str, str]:
    """KEY=VALUE lines (an `export ` prefix and quotes are tolerated). The file must not be readable by others."""
    path = os.path.expanduser(path)
    mode = os.stat(path).st_mode
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise SystemExit(f"{path} must be mode 600")
    values = {}
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.removeprefix("export ").partition("=")
        values[key.strip()] = value.strip().strip("'\"")
    return values


def write_private(path: str, text: str) -> None:
    fd = os.open(os.path.expanduser(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(os.path.expanduser(path), 0o600)


# ---------------------------------------------------------------------------
# Keycloak
# ---------------------------------------------------------------------------
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Keycloak:
    def __init__(self, base: str, ca_file: str | None = None):
        self.base = base.rstrip("/")
        context = ssl.create_default_context(cafile=ca_file) if self.base.startswith("https") else None
        self.jar = http.cookiejar.CookieJar()
        handlers = [urllib.request.HTTPCookieProcessor(self.jar), NoRedirect()]
        if context:
            handlers.append(urllib.request.HTTPSHandler(context=context))
        self.opener = urllib.request.build_opener(*handlers)

    def request(self, method: str, url: str, data: bytes | None = None, headers: dict | None = None):
        """(status, headers, body bytes); redirects are returned, not followed."""
        req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
        try:
            with self.opener.open(req, timeout=30) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as err:
            return err.code, err.headers, err.read()

    def post_form(self, url: str, fields: dict):
        return self.request("POST", url, urllib.parse.urlencode(fields).encode(),
                            {"Content-Type": "application/x-www-form-urlencoded"})

    # --- admin ---------------------------------------------------------------
    def admin_token(self, username: str, password: str) -> str:
        status, _, body = self.post_form(f"{self.base}/realms/master/protocol/openid-connect/token",
                                         {"grant_type": "password", "client_id": "admin-cli",
                                          "username": username, "password": password})
        if status != 200:
            raise SystemExit(f"Keycloak admin sign-in failed: HTTP {status}")
        return json.loads(body)["access_token"]

    def admin(self, token: str, method: str, path: str, body=None):
        status, headers, raw = self.request(
            method, f"{self.base}/admin/realms/{REALM}{path}", json.dumps(body).encode() if body is not None else None,
            {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        return status, headers, (json.loads(raw) if raw[:1] in (b"{", b"[") else None)

    def find_user(self, token: str, username: str):
        _, _, users = self.admin(token, "GET", f"/users?username={urllib.parse.quote(username)}&exact=true")
        return users[0] if users else None

    # --- browser flow --------------------------------------------------------
    def sign_in(self, username: str, password: str, otp_secret: str, redirect_uri: str, client_secret: str) -> dict:
        """Authorization code + PKCE through the login and OTP forms; returns the token response."""
        verifier, challenge = pkce_pair()
        state = secrets.token_urlsafe(12)
        query = urllib.parse.urlencode({
            "client_id": CLIENT_ID, "redirect_uri": redirect_uri, "response_type": "code", "scope": "openid",
            "state": state, "nonce": secrets.token_urlsafe(12),
            "code_challenge": challenge, "code_challenge_method": "S256"})
        status, headers, body = self.request("GET", f"{self.base}/realms/{REALM}/protocol/openid-connect/auth?{query}")
        submitted: set[str] = set()
        for _ in range(8):
            location = headers.get("Location", "")
            if status in (301, 302, 303, 307) and location.startswith(redirect_uri):
                params = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)
                if params.get("state", [""])[0] != state or "code" not in params:
                    raise SystemExit("sign-in ended without a code (" + params.get("error", ["no error"])[0] + ")")
                return self.exchange(params["code"][0], verifier, redirect_uri, client_secret)
            if status in (301, 302, 303, 307):
                status, headers, body = self.request("GET", urllib.parse.urljoin(self.base + "/", location))
                continue
            form = form_of(body.decode("utf-8", "replace"))
            if status != 200 or form is None:
                raise SystemExit(f"sign-in stopped at HTTP {status} (no form to continue)")
            action, fields = form
            action = urllib.parse.urljoin(self.base + "/", action)
            kind = "otp" if "otp" in fields else "password" if "password" in fields else ""
            if not kind:
                raise SystemExit("sign-in asks for something this script does not do (" + ",".join(sorted(fields)) + ")")
            if kind in submitted:  # the same form again: the answer was refused; do not retry (brute-force lock)
                raise SystemExit(f"sign-in refused at the {kind} form")
            submitted.add(kind)
            if kind == "otp":
                fields["otp"] = self.fresh_code(otp_secret)
            else:
                fields.update({"username": username, "password": password})
            status, headers, body = self.post_form(action, fields)
        raise SystemExit("sign-in did not finish")

    last_code_window = -1

    def fresh_code(self, otp_secret: str) -> str:
        """A TOTP code from a 30 s window not used before by this process (Keycloak refuses a reused code)."""
        window = int(time.time() // 30)
        if window <= Keycloak.last_code_window:
            time.sleep((Keycloak.last_code_window + 1) * 30 - time.time() + 1)
            window = int(time.time() // 30)
        Keycloak.last_code_window = window
        return totp(otp_secret)

    def exchange(self, code: str, verifier: str, redirect_uri: str, client_secret: str) -> dict:
        status, _, body = self.post_form(f"{self.base}/realms/{REALM}/protocol/openid-connect/token", {
            "grant_type": "authorization_code", "client_id": CLIENT_ID, "client_secret": client_secret,
            "code": code, "redirect_uri": redirect_uri, "code_verifier": verifier})
        if status != 200:
            raise SystemExit(f"token exchange failed: HTTP {status}")
        return json.loads(body)

    def refresh(self, refresh_token: str, client_secret: str) -> dict | None:
        status, _, body = self.post_form(f"{self.base}/realms/{REALM}/protocol/openid-connect/token", {
            "grant_type": "refresh_token", "client_id": CLIENT_ID, "client_secret": client_secret,
            "refresh_token": refresh_token})
        return json.loads(body) if status == 200 else None


class Session:
    """Keeps a valid access token: refresh first, full sign-in when the refresh fails."""

    def __init__(self, kc: Keycloak, user: dict, redirect_uri: str, client_secret: str):
        self.kc, self.user, self.redirect_uri, self.client_secret = kc, user, redirect_uri, client_secret
        self.tokens: dict = {}
        self.expires = 0.0
        self.logins = 0

    def token(self, force: bool = False) -> str:
        if force or time.time() > self.expires - 30:
            fresh = self.kc.refresh(self.tokens["refresh_token"], self.client_secret) if self.tokens.get("refresh_token") else None
            if fresh is None:
                fresh = self.kc.sign_in(self.user["USERNAME"], self.user["PASSWORD"], self.user["OTP_SECRET"],
                                        self.redirect_uri, self.client_secret)
                self.logins += 1
            self.tokens, self.expires = fresh, time.time() + int(fresh.get("expires_in", 300))
        return self.tokens["access_token"]


# ---------------------------------------------------------------------------
# Loan API
# ---------------------------------------------------------------------------
class Api:
    def __init__(self, url: str, session: Session):
        u = urllib.parse.urlsplit(url)
        self.host, self.port, self.tls = u.hostname, u.port or (443 if u.scheme == "https" else 80), u.scheme == "https"
        self.session, self.conn = session, None

    def call(self, method: str, path: str, body=None):
        for attempt in range(3):
            try:
                if self.conn is None:
                    cls = http.client.HTTPSConnection if self.tls else http.client.HTTPConnection
                    self.conn = cls(self.host, self.port, timeout=60)
                self.conn.request(method, path, json.dumps(body) if body is not None else None,
                                  {"Content-Type": "application/json", "Authorization": "Bearer " + self.session.token(attempt == 2)})
                r = self.conn.getresponse()
                raw = r.read()
                if r.status == 401 and attempt < 2:
                    self.session.token(True)
                    continue
                return r.status, (json.loads(raw) if raw[:1] in (b"{", b"[") else None)
            except (OSError, http.client.HTTPException):
                self.conn = None
                if attempt == 2:
                    raise
        return 0, None


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------
def admin_credentials(env_file: str) -> tuple[str, str]:
    values = read_env_file(env_file)
    password = (os.environ.get("KEYCLOAK_ADMIN_PASSWORD") or values.get("KEYCLOAK_ADMIN_PASSWORD")
                or values.get("KC_BOOTSTRAP_ADMIN_PASSWORD"))
    if not password:
        raise SystemExit(f"{env_file} has no KEYCLOAK_ADMIN_PASSWORD or KC_BOOTSTRAP_ADMIN_PASSWORD")
    return values.get("KC_BOOTSTRAP_ADMIN_USERNAME", "admin"), password


def setup(kc: Keycloak, a) -> int:
    token = kc.admin_token(*admin_credentials(a.admin_env_file))
    existing = kc.find_user(token, USERNAME)
    if existing and os.path.exists(os.path.expanduser(a.user_file)):
        print(json.dumps({"setup": "already_present"}))
        return 0
    if existing:  # no file to match it: start again so the file and the user agree
        kc.admin(token, "DELETE", f"/users/{existing['id']}")
    password, otp_secret = secrets.token_urlsafe(24), base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
    status, headers, _ = kc.admin(token, "POST", "/users", {
        "username": USERNAME, "enabled": True, "emailVerified": True, "email": f"{USERNAME}@lab.invalid",
        "firstName": "Lab", "lastName": "Underwriter",
        "credentials": [
            {"type": "password", "value": password, "temporary": False},
            {"type": "otp", "secretData": json.dumps({"value": otp_secret}),
             "credentialData": json.dumps({"subType": "totp", "digits": 6, "period": 30, "algorithm": "HmacSHA1",
                                           "secretEncoding": "BASE32"})}]})
    if status != 201:
        raise SystemExit(f"user creation failed: HTTP {status}")
    user = kc.find_user(token, USERNAME)
    # The realm adds Configure OTP to every new user; this user already has its OTP.
    kc.admin(token, "PUT", f"/users/{user['id']}", {**user, "requiredActions": []})
    _, _, role = kc.admin(token, "GET", "/roles/underwriter")
    status, _, _ = kc.admin(token, "POST", f"/users/{user['id']}/role-mappings/realm", [role])
    if status not in (200, 204):
        raise SystemExit(f"role mapping failed: HTTP {status}")
    write_private(a.user_file, f"USERNAME={USERNAME}\nPASSWORD={password}\nOTP_SECRET={otp_secret}\n")
    print(json.dumps({"setup": "created", "user_file": a.user_file}))
    return 0


def teardown(kc: Keycloak, a) -> int:
    token = kc.admin_token(*admin_credentials(a.admin_env_file))
    user = kc.find_user(token, USERNAME)
    deleted = False
    if user:
        status, _, _ = kc.admin(token, "DELETE", f"/users/{user['id']}")
        deleted = status == 204
    path = os.path.expanduser(a.user_file)
    if os.path.exists(path):
        os.remove(path)
    print(json.dumps({"teardown": "deleted" if deleted else "no_user", "file_removed": not os.path.exists(path)}))
    return 0


def decide(kc: Keycloak, a) -> int:
    user = read_env_file(a.user_file)
    client_secret = os.environ.get("STAFF_PORTAL_CLIENT_SECRET") or (
        open(os.path.expanduser(os.environ["STAFF_PORTAL_SECRET_FILE"])).read().strip()
        if os.environ.get("STAFF_PORTAL_SECRET_FILE") else "")
    if not client_secret:
        raise SystemExit("set STAFF_PORTAL_CLIENT_SECRET or STAFF_PORTAL_SECRET_FILE")
    session = Session(kc, user, a.redirect_uri, client_secret)
    api = Api(a.api_url, session)
    rng = random.Random(a.seed)
    tally = {"seen": 0, "decided": 0, "approved": 0, "rejected": 0, "with_lean": 0, "approved_against_lean": 0,
             "rejected_against_lean": 0, "unscored_rule": 0, "refused": 0, "errors": 0}
    skipped: set[str] = set()
    pause = 1.0 / a.rate if a.rate > 0 else 0.0
    queue_path = queue_url(a.reason)
    status, queue = api.call("GET", queue_path)
    if status != 200:
        print(f"queue read failed: HTTP {status}", file=sys.stderr)
        return 1
    # One shuffled pass over a page of the queue, then a fresh page, until nothing new is left or --max is reached.
    while queue is not None:
        cases = [c for c in queue if c.get("can_review") and c["application_id"] not in skipped
                 and (not c.get("lease_active") or c.get("lease_held_by_you"))]
        if not cases:
            break
        rng.shuffle(cases)
        for case in cases:
            if tally["decided"] >= a.max:
                break
            app = case["application_id"]
            skipped.add(app)
            tally["seen"] += 1
            if case.get("review_lease_required") is not False:  # leases switched off: decide without claiming
                code, _ = api.call("POST", f"/api/v1/reviews/{app}/claim")
                if code != 200:
                    tally["refused"] += 1
                    continue
            score, bands, orientation = case.get("score"), None, None
            code, explanation = api.call("GET", f"/api/v1/applications/{app}/explanation")
            if code == 200 and explanation:
                score = explanation.get("score", score)
                bands = explanation.get("bands")
                orientation = explanation.get("score_orientation")
            outcome, reason_code, kind = choose(lean(score, bands, orientation), case.get("amt_credit"), rng,
                                                a.against_lean_approve, a.against_lean_reject, a.unscored_credit_limit)
            code, _ = api.call("POST", f"/api/v1/reviews/{app}/decision",
                               {"outcome": outcome, "reason_code": reason_code, "reason": REASON_TEXT[reason_code]})
            if code == 201:
                tally["decided"] += 1
                tally[outcome] += 1
                tally[kind] += 1
            elif code in (403, 404, 409):
                tally["refused"] += 1
            else:
                tally["errors"] += 1
            if pause:
                time.sleep(pause)
        if tally["decided"] >= a.max or tally["errors"] > 20:
            break
        status, queue = api.call("GET", queue_path)
        if status != 200:
            break
    tally["sign_ins"] = session.logins
    print(json.dumps(tally))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--setup", action="store_true", help="create the throwaway underwriter and its mode-600 file")
    mode.add_argument("--teardown", action="store_true", help="delete the user and the file")
    p.add_argument("--user-file", default=os.environ.get("SIM_USER_FILE", "~/.crs-sim-underwriter.env"))
    p.add_argument("--admin-env-file", default=os.environ.get("ADMIN_ENV_FILE", "~/crs-lab.env"))
    p.add_argument("--keycloak-url", default=os.environ.get("KEYCLOAK_URL", "https://auth.credit.local"))
    p.add_argument("--ca-file", default=os.environ.get("KEYCLOAK_CA_FILE"))
    p.add_argument("--redirect-uri", default=os.environ.get("STAFF_REDIRECT_URI", "https://staff.credit.local/auth/callback"))
    p.add_argument("--api-url", default=os.environ.get("API_URL", "http://127.0.0.1:18000"))
    p.add_argument("--max", type=int, default=500, help="most cases to decide in this run")
    p.add_argument("--rate", type=float, default=2.0, help="decisions per second at most (0 = unlimited)")
    p.add_argument("--against-lean-approve", type=float, default=0.03,
                   help="share of cases leaning reject that are approved anyway")
    p.add_argument("--against-lean-reject", type=float, default=0.02,
                   help="share of cases leaning approve that are rejected anyway")
    p.add_argument("--unscored-credit-limit", type=float, default=500000.0,
                   help="unscored referrals: approve up to this requested credit, reject above")
    p.add_argument("--reason", action="append", metavar="CODE",
                   help="only referrals opened with this reason code, e.g. score_band (repeatable); default: the whole queue")
    p.add_argument("--seed", type=int, default=7)
    a = p.parse_args(argv)
    if not (0 <= a.against_lean_approve <= 1 and 0 <= a.against_lean_reject <= 1):
        p.error("the against-lean shares are in [0, 1]")
    kc = Keycloak(a.keycloak_url, a.ca_file)
    if a.setup:
        return setup(kc, a)
    if a.teardown:
        return teardown(kc, a)
    return decide(kc, a)


if __name__ == "__main__":
    sys.exit(main())
