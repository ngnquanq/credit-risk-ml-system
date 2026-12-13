"""Discord delivery of the drift alerts: payload limits, who may be pinged, and that a failure never blocks the receiver."""

from __future__ import annotations

import importlib.util
import json
import threading
from http.client import HTTPConnection
from http.server import HTTPServer
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest

ROOT = Path(__file__).resolve().parents[3]
ROUTING = ROOT / "platform/foundation/observability/monitoring/alert-routing"
spec = importlib.util.spec_from_file_location("drift_receiver_discord", ROUTING / "receiver.py")
receiver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(receiver)

URL = "https://discord.com/api/webhooks/123/secret-token"
ROLE = "<@&987654321>"


def _alert(name="CreditRiskScoreDrift", status="firing", tier="2", **annotations):
    return {"status": status, "startsAt": "2026-12-01T00:00:00Z", "endsAt": "2026-12-02T00:00:00Z",
            "labels": {"alertname": name, "model_version": "7", "tier": tier, "owner": "model"},
            "annotations": {"psi": "0.31", "summary": "Score distribution moved", **annotations}}


def _message(**kwargs):
    return receiver.sme_message(_alert(**kwargs), "model-owner-credit-risk")


class _Response:
    status = 204

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _capture(monkeypatch):
    sent = []

    def fake(request, timeout):
        sent.append((request.full_url, json.loads(request.data), timeout))
        return _Response()

    monkeypatch.setattr(receiver, "urlopen", fake)
    return sent


def test_payload_carries_the_expert_fields_and_stays_inside_discord_limits():
    payload = receiver.discord_payload(_message(summary="x" * 9000, top_csi="y" * 5000, direction="z" * 5000))
    embed = payload["embeds"][0]
    assert {f["name"] for f in embed["fields"]} >= {"Model", "PSI", "Next step", "Runbook", "Top drifting characteristics"}
    assert len(embed["title"]) <= 256 and len(embed["description"]) <= 2000
    assert all(len(f["value"]) <= 1024 and len(f["name"]) <= 256 for f in embed["fields"])
    assert len(embed["fields"]) <= 25
    assert sum(len(f["name"]) + len(f["value"]) for f in embed["fields"]) + len(embed["title"]) + len(embed["description"]) <= 6000


def test_only_a_red_firing_alert_pings_the_configured_role():
    red = receiver.discord_payload(_message(), ROLE)
    assert red["content"] == ROLE and red["allowed_mentions"] == {"parse": [], "roles": ["987654321"]}
    tier1 = receiver.discord_payload(_message(name="ApiDown", tier="1"), ROLE)
    assert tier1["content"] == ROLE
    for quiet in (_message(name="CreditRiskFeatureDrift"), _message(status="resolved")):
        payload = receiver.discord_payload(quiet, ROLE)
        assert "content" not in payload and payload["allowed_mentions"] == {"parse": []}


@pytest.mark.parametrize("mention", ["", "@everyone", "@here", "<@123>", "<@&abc>", "<@&1> and more"])
def test_a_mention_that_is_not_one_role_is_ignored(mention):
    payload = receiver.discord_payload(_message(), mention)
    assert "content" not in payload and payload["allowed_mentions"] == {"parse": []}


def test_severity_colours():
    assert receiver.severity(_message()) == "red"
    assert receiver.severity(_message(name="CreditRiskFeatureDrift")) == "amber"
    assert receiver.severity(_message(status="resolved")) == "green"


def test_nothing_is_sent_without_a_webhook(monkeypatch):
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
    sent = _capture(monkeypatch)
    receiver.deliver_discord([_message()])
    assert sent == []


def test_a_url_that_is_not_a_discord_webhook_is_refused(monkeypatch, capsys):
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "http://169.254.169.254/latest/meta-data")
    sent = _capture(monkeypatch)
    receiver.deliver_discord([_message()])
    assert sent == [] and "discord_delivery_skipped" in capsys.readouterr().out


def test_each_alert_is_posted_with_a_short_timeout(monkeypatch):
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", URL)
    monkeypatch.setenv("DISCORD_MENTION", ROLE)
    sent = _capture(monkeypatch)
    receiver.deliver_discord([_message(), _message(name="CreditRiskFeatureDrift")])
    assert [s[0] for s in sent] == [URL, URL] and all(s[2] <= 5 for s in sent)
    assert sent[0][1]["content"] == ROLE and "content" not in sent[1][1]


@pytest.mark.parametrize("failure", [URLError("down"), TimeoutError("slow"),
                                     HTTPError(URL, 429, "rate limited", {}, BytesIO())])
def test_a_discord_failure_is_logged_without_the_secret_and_never_raised(monkeypatch, capsys, failure):
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", URL)

    def boom(request, timeout):
        raise failure

    monkeypatch.setattr(receiver, "urlopen", boom)
    receiver.deliver_discord([_message()])
    out = capsys.readouterr().out
    assert "discord_delivery" in out and "secret-token" not in out


def test_the_handler_answers_200_and_delivers_after_the_alertmanager_post(monkeypatch):
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", URL)
    monkeypatch.delenv("DRIFT_AIRFLOW_URL", raising=False)
    sent = _capture(monkeypatch)
    server = HTTPServer(("127.0.0.1", 0), receiver.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        conn = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request("POST", "/model-owner-credit-risk", json.dumps({"status": "firing", "alerts": [_alert()]}))
        assert conn.getresponse().status == 200
    finally:
        server.shutdown()
        server.server_close()
    assert len(sent) == 1 and sent[0][1]["embeds"][0]["title"].startswith("FIRING")


def test_the_manifest_reads_the_webhook_from_an_optional_secret_and_never_holds_it():
    text = (ROUTING / "receiver.yaml").read_text()
    assert "secretKeyRef: {name: drift-discord, key: url, optional: true}" in text
    assert "discord.com/api/webhooks" not in text
