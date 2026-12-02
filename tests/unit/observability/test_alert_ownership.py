"""Every alert we own names an owner, a tier and an existing runbook; SLO rules use consistent windows."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
MON = ROOT / "platform/foundation/observability/monitoring"
FILES = [*sorted((MON / "rules").glob("*.yaml")), MON / "model-drift/rules.yaml"]
RUNBOOK_URL = re.compile(r"^https://github\.com/ngnquanq/credit-risk-ml-system/blob/master/docs/runbooks/([\w-]+\.md)$")


def _alerts():
    for f in FILES:
        for doc in yaml.safe_load_all(f.read_text()):
            if doc and doc.get("kind") == "PrometheusRule":
                for group in doc["spec"]["groups"]:
                    for rule in group["rules"]:
                        if "alert" in rule:
                            yield f.name, rule


def test_we_own_alerts():
    assert len(list(_alerts())) >= 19


@pytest.mark.parametrize("file,rule", list(_alerts()), ids=lambda v: v["alert"] if isinstance(v, dict) else v)
def test_alert_has_owner_tier_and_runbook(file, rule):
    labels, ann = rule.get("labels", {}), rule.get("annotations", {})
    assert labels.get("owner") in {"platform", "data", "model"}, rule["alert"]
    assert str(labels.get("tier")) in {"1", "2", "3"}, rule["alert"]
    m = RUNBOOK_URL.match(ann.get("runbook_url", ""))
    assert m, f"{rule['alert']} needs a runbook_url into docs/runbooks"
    assert (ROOT / "docs/runbooks" / m.group(1)).is_file(), rule["alert"]


def test_every_runbook_is_linked_from_the_index():
    index = (ROOT / "docs/runbooks/README.md").read_text()
    for _, rule in _alerts():
        name = RUNBOOK_URL.match(rule["annotations"]["runbook_url"]).group(1)
        assert f"]({name})" in index, name


def test_slo_burn_alerts_use_workbook_windows_and_rates():
    slo = yaml.safe_load((MON / "rules/slo.yaml").read_text())
    alerts = {r["alert"]: r for g in slo["spec"]["groups"] for r in g["rules"] if "alert" in r}
    assert len(alerts) == 6
    for name, rule in alerts.items():
        windows = ("1h", "5m") if name.endswith("Fast") else ("6h", "30m")
        mult = 14.4 if name.endswith("Fast") else 6
        assert all(f"error_ratio_rate{w}" in rule["expr"] for w in windows), name
        budget = {"ApiAvailability": 0.005, "DecisionLatency": 0.05, "DecisionCompleteness": 0.01}[
            re.match(r"Slo(\w+?)Burn", name).group(1)]
        assert all(abs(float(t) - round(mult * budget, 6)) < 1e-9 for t in re.findall(r"> ([\d.]+)", rule["expr"])), name


@pytest.mark.skipif(shutil.which("promtool") is None, reason="promtool not installed")
def test_promtool_accepts_rule_groups(tmp_path):
    for f in FILES:
        for doc in yaml.safe_load_all(f.read_text()):
            if doc and doc.get("kind") == "PrometheusRule":
                out = tmp_path / f"{doc['metadata']['name']}.yaml"
                out.write_text(yaml.safe_dump({"groups": doc["spec"]["groups"]}))
                subprocess.run(["promtool", "check", "rules", str(out)], check=True)
