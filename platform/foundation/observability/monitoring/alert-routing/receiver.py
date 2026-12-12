"""In-cluster Alertmanager webhook receiver for the model monitoring alerts.

It records routing evidence and can submit score-drift evaluations to Airflow.

Standard library only: it runs from a ConfigMap in a stock python image.
"""

from __future__ import annotations

import hashlib
import json
import os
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
RUNBOOK_FALLBACK = "https://github.com/ngnquanq/credit-risk-ml-system/blob/master/docs/runbooks/score-psi-breach.md"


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
        "runbook": ann.get("runbook_url") or RUNBOOK_FALLBACK,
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
            self.send_response(400)
        except (URLError, OSError):
            self.send_response(503)
        else:
            self.send_response(200)
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        self.send_response(200 if self.path in {"/healthz", "/"} else 404)
        self.end_headers()

    def log_message(self, *args) -> None:  # access log noise; the structured lines above are the record
        return


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
    HTTPServer(("0.0.0.0", port), Handler).serve_forever()
