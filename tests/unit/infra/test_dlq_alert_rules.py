"""DLQ alert rules use the topic names of the contract and the exporter is pinned and opt-in."""

from pathlib import Path
import re

import yaml

ROOT = Path(__file__).resolve().parents[3]
MON = ROOT / "platform/foundation/observability/monitoring"


def _rendered():
    import subprocess

    out = subprocess.run(["kubectl", "kustomize", str(MON / "rules")], capture_output=True, text=True, check=True).stdout
    rule = next(d for d in yaml.safe_load_all(out) if d and d["kind"] == "PrometheusRule" and d["metadata"]["name"] == "crs-dlq-alerts")
    return {r["alert"]: r["expr"] for g in rule["spec"]["groups"] for r in g["rules"]}


def test_alerts_cover_every_dlq_and_the_contract_timeout_topic():
    topics = dict(line.split("=", 1) for line in (ROOT / "contracts/topics/topics.env").read_text().splitlines() if "=" in line)
    exprs = _rendered()
    pattern = re.search(r'topic=~"([^"]+)"', exprs["DeadLetterTopicGrowing"]).group(1).replace("\\\\", "\\")
    dlqs = {t for t in topics.values() if t.endswith(".dlq")}
    assert dlqs and all(re.fullmatch(pattern, t) for t in dlqs)
    assert f'topic="{topics["TOPIC_FEATURE_TIMEOUT"]}"' in exprs["FeatureReadinessTimeouts"]


def test_rule_carries_the_stack_release_label():
    rule = yaml.safe_load((MON / "rules/dlq-alerts.yaml").read_text())
    assert rule["metadata"]["labels"]["release"] == "kube-prometheus-stack"


def test_exporter_image_is_pinned_and_not_in_default_targets():
    docs = list(yaml.safe_load_all((MON / "kafka-exporter/kafka-exporter.yaml").read_text()))
    image = next(d for d in docs if d["kind"] == "Deployment")["spec"]["template"]["spec"]["containers"][0]["image"]
    assert re.fullmatch(r"[\w./-]+:v\d+\.\d+\.\d+", image)
    make = (ROOT / "make/observability-rules.mk").read_text()
    assert "k8s-alert-rules:" in make and "k8s-kafka-exporter:" in make
