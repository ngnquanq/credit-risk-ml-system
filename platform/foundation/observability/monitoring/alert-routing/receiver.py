"""In-cluster Alertmanager webhook receiver for the model monitoring alerts.

It records routing evidence, can submit score-drift evaluations to Airflow and, when a webhook is configured,
posts each alert to one Discord channel.

Standard library only: it runs from a ConfigMap in a stock python image.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import sys
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

# One queue per route; the Alertmanager route sends to /<queue>.
QUEUES = {
    "data-engineering": "Data engineering: an input defect blocks retraining and every model decision about this window.",
    "model-owner": "Model owner: feature drift with a stable score; a ticket, no automatic action.",
    "model-owner-credit-risk": "Model owner and credit risk manager: sustained score drift; a policy review package, no automatic change.",
    "validation": "Model validation: the challenger disagrees with the champion.",
    "platform": "Platform owner: availability, latency and probes (docs/runbooks/slo.md).",
    "model": "Model owner: scoring availability, decision completeness and overrides.",
    "data": "Data owner: dead letters, feature coverage and warehouse freshness.",
    "watchdog": "Heartbeat: the always-firing AlertPathHeartbeat alert proves Prometheus, Alertmanager and this receiver are connected.",
}
PSI_BANDS = "stable below 0.10, investigate 0.10 to 0.25, shift at or above 0.25"
ACTIONS = {
    "CreditRiskInputQuality": "Fix the input at its source first (docs/runbooks/feature-coverage-drop.md). Score and feature drift are suppressed until it clears.",
    "CreditRiskFeatureDrift": "Open a ticket; compare the drifting characteristics with the review mix. No retraining without new labelled outcomes.",
    "CreditRiskScoreDrift": "Review the policy package (strategy curve and recommendation). Cutoffs change only through a signed contracts/policy/credit_policy.yaml.",
    "CreditRiskChallengerDisagreement": "Validation reviews the disagreeing pairs; promotion stays behind both sign-offs.",
}
REQUIRED_QUEUE = {
    "CreditRiskInputQuality": "data-engineering",
    "CreditRiskFeatureDrift": "model-owner",
    "CreditRiskScoreDrift": "model-owner-credit-risk",
    "CreditRiskChallengerDisagreement": "validation",
}
DASHBOARD = "http://kube-prometheus-stack-grafana.monitoring.svc/d/crs-model-risk"
RUNBOOK_CANONICAL = "https://github.com/ngnquanq/credit-risk-ml-system/blob/master/"
RUNBOOK_FALLBACK = RUNBOOK_CANONICAL + "docs/runbooks/score-psi-breach.md"


def resolve_runbook(url: str) -> str:
    """Rules carry canonical runbook links. An environment that deploys another revision sets RUNBOOK_BASE_URL (for example the repository blob URL of its release tag) and gets links to the runbooks it actually runs."""
    base = os.getenv("RUNBOOK_BASE_URL", "")
    return base.rstrip("/") + "/" + url[len(RUNBOOK_CANONICAL):] if base and url.startswith(RUNBOOK_CANONICAL) else url


def sme_message(alert: dict, queue: str) -> dict:
    """The message a subject-matter expert gets: model, window, N, PSI against thresholds, direction, impact, top
    drifting characteristics, actions, dashboard and runbook. Values come from the alert's own annotations, which the
    Prometheus rule fills from the monitoring metrics; anything the alert lacks is reported as unavailable, never guessed."""
    labels, ann = alert.get("labels") or {}, alert.get("annotations") or {}

    def got(key: str) -> str:
        return ann.get(key) or "unavailable"

    name = labels.get("alertname", "unknown")
    return {
        "queue": queue,
        "alert": name,
        "owner": labels.get("owner", "unavailable"),
        "tier": labels.get("tier", "unavailable"),
        "status": alert.get("status", "firing"),
        "model": labels.get("model_version", "unavailable"),
        "window": {"from": alert.get("startsAt"), "to": alert.get("endsAt") if alert.get("status") == "resolved" else "ongoing"},
        "scored_events": got("events"),
        "psi": {"value": got("psi"), "thresholds": PSI_BANDS},
        "direction": got("direction"),
        "impact": {"approval_rate": got("approval_rate"), "manual_review_rate": got("manual_review_rate")},
        "top_drifting_characteristics": got("top_csi"),
        "summary": got("summary"),
        "actions": ACTIONS.get(name, "Follow the runbook."),
        "dashboard": DASHBOARD,
        "runbook": resolve_runbook(ann.get("runbook_url") or RUNBOOK_FALLBACK),
    }


def handle(path: str, payload: dict) -> list[dict]:
    """One message per alert, for the queue named in the path; an unknown queue is an error, not a silent drop."""
    queue = path.strip("/")
    if queue not in QUEUES:
        raise KeyError(queue)
    messages = []
    for alert in payload.get("alerts") or []:
        message = sme_message(alert, queue)
        expected = REQUIRED_QUEUE.get(message["alert"])
        if expected is not None and expected != queue:
            message["routing_warning"] = f"{message['alert']} belongs to {expected}"
        messages.append(message)
    return messages


def submit_score_drift(queue: str, payload: dict) -> None:
    endpoint = os.getenv("DRIFT_AIRFLOW_URL")
    if not endpoint or queue != "model-owner-credit-risk" or payload.get("status") != "firing":
        return
    for alert in payload.get("alerts", []):
        labels = alert.get("labels") or {}
        if labels.get("alertname") != "CreditRiskScoreDrift" or alert.get("status") != "firing":
            continue
        fingerprint = alert.get("fingerprint")
        started = alert.get("startsAt")
        version = labels.get("model_version")
        if not all(isinstance(value, str) and value for value in (fingerprint, started, version)):
            raise ValueError("score drift alert lacks a stable identity")
        revision = (alert.get("annotations") or {}).get("evidence_revision", "")
        digest = hashlib.sha256(json.dumps([version, fingerprint, started, revision]).encode()).hexdigest()
        run_id = "score-drift-" + digest
        with open("/var/run/drift-airflow/authorization", encoding="utf-8") as credential:
            authorization = credential.read().strip()
        body = {"dag_run_id": run_id, "conf": {"status": "firing", "alerts": [alert]}}
        url = endpoint.rstrip("/") + "/api/v1/dags/evaluate_credit_retraining/dagRuns"
        request = Request(url, data=json.dumps(body).encode(), headers={
            "Authorization": authorization,
            "Content-Type": "application/json",
        })
        try:
            with urlopen(request, timeout=5) as response:
                status = response.status
        except HTTPError as error:
            if error.code != 409:
                raise
            status = error.code
        print(json.dumps({"event": "airflow_evaluation_delivery", "fingerprint": fingerprint,
                          "model_version": version, "dag_run_id": run_id, "status": status}), flush=True)


STARTED = time.time()
WATCHDOG_ALERT = "AlertPathHeartbeat"
WATCHDOG_POST_EVERY = 6 * 3600  # Alertmanager repeats the heartbeat hourly; the channel sees one message per 6 hours
_deliveries: dict[str, int] = {}
_state = {"watchdog_seen": STARTED, "watchdog_posted": 0.0}


def render_metrics() -> str:
    """Prometheus text format: Discord delivery outcomes and when the Watchdog heartbeat last arrived. Never holds a secret."""
    lines = ["# HELP drift_receiver_discord_deliveries_total Discord posts by outcome (HTTP status or error class).",
             "# TYPE drift_receiver_discord_deliveries_total counter"]
    for status, count in sorted(_deliveries.items()):
        lines.append(f'drift_receiver_discord_deliveries_total{{status="{status}"}} {count}')
    configured = int(os.getenv("DISCORD_WEBHOOK_URL", "").startswith(DISCORD_PREFIXES))
    lines += ["# HELP drift_receiver_discord_configured 1 when a Discord webhook URL with a valid prefix is set, else 0.",
              "# TYPE drift_receiver_discord_configured gauge",
              f"drift_receiver_discord_configured {configured}"]
    lines += ["# HELP drift_receiver_watchdog_last_seen_timestamp_seconds Last Watchdog heartbeat received (process start until the first one).",
              "# TYPE drift_receiver_watchdog_last_seen_timestamp_seconds gauge",
              f"drift_receiver_watchdog_last_seen_timestamp_seconds {_state['watchdog_seen']:.0f}"]
    return "\n".join(lines) + "\n"


def note_watchdog(messages: list[dict]) -> list[dict]:
    """Record every heartbeat; keep only one per WATCHDOG_POST_EVERY seconds for the channel."""
    kept, now = [], time.time()
    for message in messages:
        if message["alert"] != WATCHDOG_ALERT:
            kept.append(message)
            continue
        _state["watchdog_seen"] = now
        if message["status"] == "firing" and now - _state["watchdog_posted"] >= WATCHDOG_POST_EVERY:
            _state["watchdog_posted"] = now
            kept.append(message)
    return kept


DISCORD_PREFIXES = ("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/")
DISCORD_ROLE = re.compile(r"^<@&\d{1,25}>$")
RED_ALERTS = {"CreditRiskScoreDrift"}
COLOURS = {"red": 0xE03131, "amber": 0xF08C00, "green": 0x2F9E44}


def _clip(text, limit: int) -> str:
    text = str(text)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def severity(message: dict) -> str:
    """green once resolved; red for tier 1 or sustained score drift; amber for everything else."""
    if message.get("status") == "resolved" or message.get("alert") == WATCHDOG_ALERT:
        return "green"
    return "red" if message.get("tier") == "1" or message.get("alert") in RED_ALERTS else "amber"


def discord_payload(message: dict, mention: str = "") -> dict:
    """One embed per alert, inside Discord's limits. Only the role in `mention` can be pinged, and only for a red alert."""
    level = severity(message)
    if message["alert"] == WATCHDOG_ALERT:
        return {"allowed_mentions": {"parse": []}, "embeds": [{
            "title": "Alert path alive", "color": COLOURS["green"],
            "description": "Prometheus, Alertmanager and the drift receiver are working. If this message stops arriving, the alert path is down.",
        }]}
    fields = [
        ("Model", message["model"]),
        ("Queue", message["queue"]),
        ("PSI", f"{message['psi']['value']} ({message['psi']['thresholds']})"),
        ("Direction", message["direction"]),
        ("Approval rate / manual review", f"{message['impact']['approval_rate']} / {message['impact']['manual_review_rate']}"),
        ("Top drifting characteristics", message["top_drifting_characteristics"]),
        ("Next step", message["actions"]),
        ("Runbook", message["runbook"]),
    ]
    payload = {
        "allowed_mentions": {"parse": []},
        "embeds": [{
            "title": _clip(f"{message['status'].upper()}: {message['alert']}", 256),
            "description": _clip(message["summary"], 2000),
            "color": COLOURS[level],
            "fields": [{"name": _clip(name, 256), "value": _clip(value, 1024), "inline": False} for name, value in fields],
        }],
    }
    if level == "red" and DISCORD_ROLE.match(mention or ""):
        payload["content"] = mention
        payload["allowed_mentions"] = {"parse": [], "roles": [mention[3:-1]]}
    return payload


def deliver_discord(messages: list[dict]) -> bool:
    """Post each message to the configured Discord webhook. A delivery problem is logged and never raised, so it cannot
    block the Airflow bridge; the webhook URL is a secret and is never logged. Returns False when any post failed, so the
    caller can answer 503 and let Alertmanager retry (the Airflow bridge is idempotent; the channel may see a repeat)."""
    url = os.getenv("DISCORD_WEBHOOK_URL", "")
    mode = os.getenv("DISCORD_ENABLED", "auto").strip().lower()
    if mode == "false":
        return True
    required = mode == "true"  # explicitly enabled: a missing or wrong webhook is a failure, not a silent skip
    if not url:
        if required:
            print(json.dumps({"event": "discord_delivery_failed", "reason": "DISCORD_ENABLED=true but no webhook is configured"}), flush=True)
        return not required
    if not url.startswith(DISCORD_PREFIXES):
        print(json.dumps({"event": "discord_delivery_skipped", "reason": "webhook url is not a Discord webhook"}), flush=True)
        return not required  # a retry cannot fix a wrong URL; only an explicit enable treats it as a failure
    delivered = True
    mention = os.getenv("DISCORD_MENTION", "")
    for message in messages:
        body = json.dumps(discord_payload(message, mention)).encode()
        request = Request(url, data=body, headers={"Content-Type": "application/json", "User-Agent": "crs-drift-receiver"})
        try:
            with urlopen(request, timeout=5) as response:
                status = response.status
        except HTTPError as error:
            status = error.code
        except (URLError, OSError) as error:
            status = type(error).__name__
        _deliveries[str(status)] = _deliveries.get(str(status), 0) + 1
        if not (isinstance(status, int) and 200 <= status < 300):
            delivered = False
        print(json.dumps({"event": "discord_delivery", "alert": message["alert"], "queue": message["queue"], "status": status}), flush=True)
    return delivered


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802 - http.server API
        try:
            size = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(min(size, 1_000_000)))
            messages = handle(self.path, payload)
        except (ValueError, KeyError, TypeError):
            self.send_response(400)
            self.end_headers()
            return
        stamp = datetime.now(timezone.utc).isoformat()
        for message in messages:
            print(json.dumps({"received_at": stamp, "event": "alert_routed", **message}, sort_keys=True), flush=True)
        # The raw group payload is logged once too, so the exact Alertmanager notification is evidence.
        print(json.dumps({"received_at": stamp, "event": "alertmanager_payload", "queue": self.path.strip("/"),
                          "payload": payload}, sort_keys=True), flush=True)
        try:
            submit_score_drift(self.path.strip("/"), payload)
        except ValueError:
            status = 400
        except (URLError, OSError):
            status = 503
        else:
            status = 200
        # After the Airflow bridge, so a Discord problem can never block it. A failed post answers 503, so Alertmanager
        # retries with its own backoff; the channel may then see the same alert twice, which is cheaper than a missed ping.
        if not deliver_discord(note_watchdog(messages)) and status == 200:
            status = 503
        self.send_response(status)
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/metrics":
            body = render_metrics().encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200 if self.path in {"/healthz", "/"} else 404)
        self.end_headers()

    def log_message(self, *args) -> None:  # access log noise; the structured lines above are the record
        return


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
    HTTPServer(("0.0.0.0", port), Handler).serve_forever()
