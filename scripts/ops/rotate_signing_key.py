#!/usr/bin/env python3
"""Rotate the token signing key of a Keycloak realm in four separate, checked steps (W2, ADR-0022, SP 800-57).

  status    list the RSA key providers of the realm and the state of each
  add       new rsa-generated provider with a higher priority (Keycloak signs new tokens with it at once)
  passivate older active providers become passive: they stay in the JWKS to verify tokens, never sign
            allowed when the newest provider is at least WAIT old
  disable   passive providers leave the JWKS (tokens signed by them now fail); allowed WAIT after passivation
  delete    disabled providers are removed; allowed GRACE after disabling

WAIT is max(accessTokenLifespan, ssoSessionMaxLifespan) of the realm, so no token or refresh token signed by the old key is
still alive. GRACE defaults to the same value. Every step is a dry run unless --apply is given. State lives in the provider
name: rsa-<UTC time>, then -passive-<time>, then -disabled-<time>.

Run it from a machine with kubectl access. The admin credentials are read inside the pod from its own environment
(Secret keycloak-admin) and never pass through this process. Private keys are never read, and public keys, certificates and
credentials are never printed: only provider names, kids, priorities and states.

  scripts/ops/rotate_signing_key.py status --realm customers
  scripts/ops/rotate_signing_key.py add --realm customers [--apply]

Two backends: ``kubectl`` (default, kcadm inside the pod) and ``rest`` (Keycloak admin REST API; used by the CronJob
``signing-key-rotation``, which has no kubectl). With APP_AUDIT_DATABASE_URL or --audit-url-file every applied or refused
step is also appended to the hash-chained audit trail (action ``signing_key_rotation``: actor, realm, step, key ids,
never key material); if that write fails the exit status is 4.
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Optional

PROVIDER_TYPE = "org.keycloak.keys.KeyProvider"
TS_FORMAT = "%Y%m%dT%H%M%SZ"
_TS = r"(\d{8}T\d{6}Z)"
_NAME = re.compile(rf"^(?:rsa-generated|rsa-{_TS})(?:-passive-{_TS})?(?:-disabled-{_TS})?$")  # rsa-generated: from the realm file
LOGIN = (
    'K=/opt/keycloak/bin/kcadm.sh\n'
    '$K config credentials --server http://localhost:8080 --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME" '
    '--password "$KC_BOOTSTRAP_ADMIN_PASSWORD" >/dev/null 2>&1 || { echo "admin login failed" >&2; exit 1; }\n'
)


class RotationError(Exception):
    pass


def _parse_ts(value: Optional[str]) -> Optional[datetime]:
    return datetime.strptime(value, TS_FORMAT).replace(tzinfo=timezone.utc) if value else None


def _fmt(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime(TS_FORMAT)


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    priority: int
    enabled: bool
    active: bool
    kid: str = ""

    @property
    def state(self) -> str:
        if not self.enabled:
            return "disabled"
        return "active" if self.active else "passive"

    def _stamp(self, group: int) -> Optional[datetime]:
        m = _NAME.match(self.name)
        return _parse_ts(m.group(group)) if m else None  # group 1 is empty for the realm-file provider

    @property
    def created(self) -> Optional[datetime]:  # None for the provider that came with the realm file
        return self._stamp(1)

    @property
    def passivated(self) -> Optional[datetime]:
        return self._stamp(2)

    @property
    def disabled_at(self) -> Optional[datetime]:
        return self._stamp(3)


Runner = Callable[[str], str]  # kcadm script -> stdout


def kubectl_runner(namespace: str, pod: str) -> Runner:
    def run(script: str) -> str:
        proc = subprocess.run(
            ["kubectl", "exec", "-i", "-n", namespace, pod, "--", "bash", "-s"],
            input=LOGIN + script, capture_output=True, text=True,
        )
        if proc.returncode != 0:
            raise RotationError(f"kcadm failed ({proc.returncode}): {proc.stderr.strip()[:300]}")
        return proc.stdout
    return run


class Realm:
    def __init__(self, run: Runner, realm: str):
        self.run, self.realm = run, realm

    def settings(self) -> dict:
        return json.loads(self.run(f"$K get realms/{self.realm} --fields id,accessTokenLifespan,ssoSessionMaxLifespan"))

    def providers(self) -> list[Provider]:
        comps = json.loads(self.run(
            f"$K get components -r {self.realm} -q type={PROVIDER_TYPE} --fields 'id,name,providerId,config(priority,enabled,active)'"))
        kids = {
            k["providerId"]: k["kid"]
            for k in json.loads(self.run(f"$K get keys -r {self.realm}")).get("keys", [])
            if k.get("type") == "RSA" and k.get("use", "SIG") == "SIG"
        }
        out = []
        for c in comps:
            if c.get("providerId") != "rsa-generated":
                continue
            cfg = c.get("config", {})
            def first(key, default):
                return (cfg.get(key) or [default])[0]

            out.append(Provider(
                id=c["id"], name=c["name"], priority=int(first("priority", "0")),
                enabled=first("enabled", "true") == "true", active=first("active", "true") == "true",
                kid=kids.get(c["id"], ""),
            ))
        return sorted(out, key=lambda p: -p.priority)

    def create(self, realm_id: str, name: str, priority: int) -> None:
        self.run(
            f"$K create components -r {self.realm} -s name={name} -s providerId=rsa-generated -s providerType={PROVIDER_TYPE} "
            f"-s parentId={realm_id} -s 'config.priority=[\"{priority}\"]' -s 'config.enabled=[\"true\"]' "
            f"-s 'config.active=[\"true\"]' -s 'config.keySize=[\"2048\"]' -s 'config.algorithm=[\"RS256\"]' >/dev/null")

    def update(self, provider: Provider, name: str, enabled: bool, active: bool) -> None:
        self.run(
            f"$K update components/{provider.id} -r {self.realm} -s name={name} "
            f"-s 'config.enabled=[\"{str(enabled).lower()}\"]' -s 'config.active=[\"{str(active).lower()}\"]' >/dev/null")

    def delete(self, provider: Provider) -> None:
        self.run(f"$K delete components/{provider.id} -r {self.realm}")


class RestRealm(Realm):
    """Same operations as Realm, through the Keycloak admin REST API (no kubectl, no kcadm)."""

    def __init__(self, base_url: str, realm: str, username: str, password: str, http=None):
        self.base, self.realm = base_url.rstrip("/"), realm
        self._user, self._password = username, password
        self._http = http or self._urllib
        self._token: Optional[str] = None

    @staticmethod
    def _urllib(method: str, url: str, headers: dict, body: Optional[bytes]) -> tuple[int, bytes]:
        if not url.startswith(("http://", "https://")):
            raise RotationError("refusing a non-HTTP Keycloak URL")
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:  # nosec B310 - scheme checked above
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def _login(self) -> str:
        body = urllib.parse.urlencode({"grant_type": "password", "client_id": "admin-cli",
                                       "username": self._user, "password": self._password}).encode()
        status, data = self._http("POST", f"{self.base}/realms/master/protocol/openid-connect/token",
                                  {"Content-Type": "application/x-www-form-urlencoded"}, body)
        if status != 200:
            raise RotationError(f"admin login failed (HTTP {status})")
        return json.loads(data)["access_token"]

    def _call(self, method: str, path: str, payload=None):
        if self._token is None:
            self._token = self._login()
        headers = {"Authorization": f"Bearer {self._token}"}
        body = None
        if payload is not None:
            body, headers["Content-Type"] = json.dumps(payload).encode(), "application/json"
        status, data = self._http(method, f"{self.base}/admin/realms{path}", headers, body)
        if status >= 300:
            raise RotationError(f"Keycloak admin API {method} {path.split('?')[0]} failed (HTTP {status})")
        return json.loads(data) if data else None

    def settings(self) -> dict:
        r = self._call("GET", f"/{self.realm}")
        return {k: r[k] for k in ("id", "accessTokenLifespan", "ssoSessionMaxLifespan")}

    def providers(self) -> list[Provider]:
        comps = self._call("GET", f"/{self.realm}/components?type={urllib.parse.quote(PROVIDER_TYPE)}")
        kids = {k["providerId"]: k["kid"] for k in self._call("GET", f"/{self.realm}/keys").get("keys", [])
                if k.get("type") == "RSA" and k.get("use", "SIG") == "SIG"}
        out = []
        for c in comps:
            if c.get("providerId") != "rsa-generated":
                continue
            cfg = c.get("config", {})
            def first(key, default):
                return (cfg.get(key) or [default])[0]
            out.append(Provider(id=c["id"], name=c["name"], priority=int(first("priority", "0")),
                                enabled=first("enabled", "true") == "true", active=first("active", "true") == "true",
                                kid=kids.get(c["id"], "")))
        return sorted(out, key=lambda p: -p.priority)

    def create(self, realm_id: str, name: str, priority: int) -> None:
        self._call("POST", f"/{self.realm}/components", {
            "name": name, "providerId": "rsa-generated", "providerType": PROVIDER_TYPE, "parentId": realm_id,
            "config": {"priority": [str(priority)], "enabled": ["true"], "active": ["true"],
                       "keySize": ["2048"], "algorithm": ["RS256"]}})

    def update(self, provider: Provider, name: str, enabled: bool, active: bool) -> None:
        comp = self._call("GET", f"/{self.realm}/components/{provider.id}")
        comp["name"] = name
        comp.setdefault("config", {}).update({"enabled": [str(enabled).lower()], "active": [str(active).lower()]})
        self._call("PUT", f"/{self.realm}/components/{provider.id}", comp)

    def delete(self, provider: Provider) -> None:
        self._call("DELETE", f"/{self.realm}/components/{provider.id}")


def _read_file(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read().strip()


def _base(provider: Provider) -> str:
    if not _NAME.match(provider.name):
        raise RotationError(f"provider {provider.name} does not follow the naming scheme; rename it in the admin console first")
    return provider.name


def _age(since: datetime, now: datetime) -> float:
    return (now - since).total_seconds()


def plan(step: str, providers: list[Provider], wait: int, grace: int, now: datetime) -> tuple[list[tuple], list[str]]:
    """Return (actions, notes). An action is (verb, provider, new_name). Raises RotationError when the step is not allowed."""
    notes: list[str] = []
    actives = [p for p in providers if p.state == "active"]
    if step == "add":
        if len(actives) != 1:
            raise RotationError(f"expected exactly one active signing provider, found {len(actives)}; finish the previous rotation first")
        if any(p.state == "passive" for p in providers):
            raise RotationError("a passive provider exists; run disable and delete for the previous rotation first")
        return [("create", None, "rsa-" + _fmt(now))], notes
    if step == "passivate":
        if len(actives) < 2:
            raise RotationError("nothing to passivate: only one active provider")
        newest = actives[0]
        if newest.created is None:
            raise RotationError(f"newest active provider {newest.name} has no timestamp name; it was not created by this script")
        age = _age(newest.created, now)
        if age < wait:
            raise RotationError(f"too early: {newest.name} is {int(age)} s old, wait {wait} s before passivating the old key")
        return [("passivate", p, f"{_base(p)}-passive-{_fmt(now)}") for p in actives[1:]], notes
    if step == "disable":
        passive = [p for p in providers if p.state == "passive"]
        if not passive:
            raise RotationError("no passive provider")
        if not actives:
            raise RotationError("refusing: no active signing provider would remain")
        actions = []
        for p in passive:
            since = p.passivated
            if since is None:
                raise RotationError(f"{p.name} has no passivation time in its name; it was not passivated by this script")
            if _age(since, now) < wait:
                raise RotationError(f"too early: {p.name} was passivated {int(_age(since, now))} s ago, wait {wait} s")
            actions.append(("disable", p, f"{p.name}-disabled-{_fmt(now)}"))
        return actions, notes
    if step == "delete":
        disabled = [p for p in providers if p.state == "disabled"]
        if not disabled:
            raise RotationError("no disabled provider")
        if not actives:
            raise RotationError("refusing: no active signing provider would remain")
        actions = []
        for p in disabled:
            since = p.disabled_at
            if since is None:
                raise RotationError(f"{p.name} has no disabling time in its name")
            if _age(since, now) < grace:
                raise RotationError(f"too early: {p.name} was disabled {int(_age(since, now))} s ago, grace is {grace} s")
            actions.append(("delete", p, ""))
        return actions, notes
    raise RotationError(f"unknown step {step}")


def describe(p: Provider) -> str:
    return f"{p.name:<58} {p.state:<8} priority={p.priority:<4} kid={p.kid or '-'}"


AUDIT_SINK: Optional[Callable[[str, str, str, list], None]] = None  # set by main(): writes to the E13 trail
AUDIT_FAILED = False


def audit(realm: str, step: str, outcome: str, kids: list[str]) -> None:
    """One structured line on stderr, and the E13 audit trail when a sink is configured."""
    global AUDIT_FAILED
    print(json.dumps({"event": "key.rotation", "realm": realm, "step": step, "kids": kids, "result": outcome,
                      "at": _fmt(datetime.now(timezone.utc))}), file=sys.stderr)
    if AUDIT_SINK is not None:
        try:
            AUDIT_SINK(realm, step, outcome, kids)
        except Exception as exc:  # the rotation happened; say loudly that the record did not
            AUDIT_FAILED = True
            print(f"audit record not written: {type(exc).__name__}", file=sys.stderr)


def _audit_to_trail(audit_url: str, actor: str) -> Callable[[str, str, str, list], None]:
    """Sink writing one ``signing_key_rotation`` event. Imports the audit package lazily (repo or /app)."""
    def sink(realm: str, step: str, outcome: str, kids: list) -> None:
        here = os.path.dirname(os.path.abspath(__file__))
        for cand in (os.path.join(here, "..", "..", "services", "loan-api", "src"), "/app"):
            if os.path.isdir(os.path.join(cand, "audit")) and cand not in sys.path:
                sys.path.insert(0, cand)
        from audit.key_events import key_operation_event, record_key_operation

        event = key_operation_event(
            "signing_key_rotation", actor=actor, key_ids=kids, resource_id=f"{realm}/{step}",
            outcome="allowed" if outcome == "ok" else ("denied" if outcome == "refused" else "error"),
            realm=realm, step=step)
        asyncio.run(record_key_operation(audit_url, event))
    return sink


def execute(step: str, realm: Realm, apply: bool, wait: Optional[int], grace: Optional[int], now: Optional[datetime] = None,
            out=print) -> int:
    now = now or datetime.now(timezone.utc)
    settings = realm.settings()
    natural = max(int(settings["accessTokenLifespan"]), int(settings["ssoSessionMaxLifespan"]))
    wait_s, grace_s = (natural if wait is None else wait), (natural if grace is None else grace)
    providers = realm.providers()
    out(f"realm {realm.realm}: access token {settings['accessTokenLifespan']} s, SSO max {settings['ssoSessionMaxLifespan']} s, "
        f"wait {wait_s} s{' (overridden)' if wait is not None else ''}, grace {grace_s} s{' (overridden)' if grace is not None else ''}")
    for p in providers:
        out("  " + describe(p))
    if step == "status":
        return 0
    try:
        actions, _ = plan(step, providers, wait_s, grace_s, now)
    except RotationError as exc:
        out(f"refused: {exc}")
        audit(realm.realm, step, "refused", [p.kid for p in providers if p.kid])
        return 1
    top = max((p.priority for p in providers), default=0)
    for verb, p, new_name in actions:
        out(f"  {'would ' if not apply else ''}{verb} {p.name if p else new_name}"
            + (f" -> {new_name}" if p and new_name else "") + (f" priority {top + 100}" if verb == "create" else ""))
    if not apply:
        out("dry run: nothing changed (use --apply)")
        return 0
    for verb, p, new_name in actions:
        if verb == "create":
            realm.create(settings["id"], new_name, top + 100)
        elif verb == "passivate":
            realm.update(p, new_name, enabled=True, active=False)
        elif verb == "disable":
            realm.update(p, new_name, enabled=False, active=False)
        elif verb == "delete":
            realm.delete(p)
    after = realm.providers()
    out("after:")
    for p in after:
        out("  " + describe(p))
    if not any(p.state == "active" for p in after):
        audit(realm.realm, step, "failed: no active key", [])
        out("ERROR: no active signing key remains")
        return 1
    audit(realm.realm, step, "ok", [p.kid for p in after if p.kid])
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("step", choices=["status", "add", "passivate", "disable", "delete"])
    ap.add_argument("--realm", required=True)
    ap.add_argument("--apply", action="store_true", help="change the realm (default is a dry run)")
    ap.add_argument("--wait-seconds", type=int, help="override WAIT (lab tests only)")
    ap.add_argument("--grace-seconds", type=int, help="override GRACE (lab tests only)")
    ap.add_argument("--namespace", default="identity")
    ap.add_argument("--pod", default="keycloak-0")
    ap.add_argument("--backend", choices=["kubectl", "rest"], default="kubectl")
    ap.add_argument("--keycloak-url", default="http://keycloak.identity.svc:8080", help="rest backend: Keycloak base URL")
    ap.add_argument("--admin-user-file", default=os.environ.get("KEYCLOAK_ADMIN_USER_FILE"),
                    help="rest backend: file holding the admin user name (read-only Secret volume)")
    ap.add_argument("--admin-password-file", default=os.environ.get("KEYCLOAK_ADMIN_PASSWORD_FILE"),
                    help="rest backend: file holding the admin password")
    ap.add_argument("--audit-url-file", default=os.environ.get("APP_AUDIT_DATABASE_URL_FILE"),
                    help="file holding the audit writer URL (else APP_AUDIT_DATABASE_URL); both unset: stderr only")
    ap.add_argument("--actor", default=None, help="audit actor, default ops:<os user>")
    a = ap.parse_args(argv)
    if not re.fullmatch(r"[a-z0-9-]+", a.realm):
        ap.error("realm name must be lowercase letters, digits, dashes")
    global AUDIT_SINK
    audit_url = _read_file(a.audit_url_file) if a.audit_url_file else os.environ.get("APP_AUDIT_DATABASE_URL")
    if audit_url:
        AUDIT_SINK = _audit_to_trail(audit_url, a.actor or f"ops:{getpass.getuser()}")
    try:
        if a.backend == "rest":
            if not (a.admin_user_file and a.admin_password_file):
                ap.error("--backend rest needs --admin-user-file and --admin-password-file")
            realm = RestRealm(a.keycloak_url, a.realm, _read_file(a.admin_user_file), _read_file(a.admin_password_file))
        else:
            realm = Realm(kubectl_runner(a.namespace, a.pod), a.realm)
        code = execute(a.step, realm, a.apply, a.wait_seconds, a.grace_seconds)
    except RotationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return code or (4 if AUDIT_FAILED else 0)


if __name__ == "__main__":
    sys.exit(main())
