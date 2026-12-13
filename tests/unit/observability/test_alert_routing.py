"""Every alert we own reaches a queue, and the alerting stack is actually installed by a make target."""

import sys
from pathlib import Path

import yaml

from test_alert_ownership import _alerts

ROOT = Path(__file__).resolve().parents[3]
MON = ROOT / "platform/foundation/observability/monitoring"
sys.path.insert(0, str(MON / "alert-routing"))


def _routes():
    return yaml.safe_load((MON / "alert-routing/alertmanager-config.yaml").read_text())["spec"]


def test_every_alert_matches_a_route_with_a_queue_the_receiver_knows():
    from receiver import QUEUES

    spec = _routes()
    for _, rule in _alerts():
        labels = {"alertname": rule["alert"], **{k: str(v) for k, v in rule["labels"].items()}}
        hit = next((r for r in spec["route"]["routes"]
                    if all(labels.get(m["name"]) == m["value"] for m in r["matchers"])), None)
        assert hit, rule["alert"]
        assert hit["receiver"] in QUEUES
    assert {r["name"] for r in spec["receivers"]} - {"unrouted"} == set(QUEUES)


def test_routes_are_not_limited_to_one_namespace_and_a_make_target_installs_them():
    values = yaml.safe_load((MON / "kube-prometheus-stack/values.custom.yaml").read_text())
    assert values["alertmanager"]["alertmanagerSpec"]["alertmanagerConfigMatcherStrategy"] == {"type": "None"}
    target = (ROOT / "make/observability-rules.mk").read_text().split("\nk8s-alerting:")[1].split("\nk8s-observability:")[0]
    assert all(f"monitoring/{d}/" in target for d in ("rules", "kafka-exporter", "alert-routing"))
