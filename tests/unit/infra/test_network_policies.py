"""The namespace allow-list covers every cross-namespace address written in our manifests (threat T14)."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
POLICIES = list(yaml.safe_load_all((ROOT / "platform/foundation/network-policies/ingress-allow-list.yaml").read_text()))
HOST = re.compile(r"\b[a-z0-9-]+\.([a-z0-9-]+)\.svc\b")
SKIP = {"charts", "templates", "crds", "vendor", "rendered", "targets", "kube-prometheus-stack", "eck-operator", "jaeger", "node_modules"}


def _allowed() -> dict:
    return {p["metadata"]["namespace"]: {
        peer["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"]
        for peer in p["spec"]["ingress"][0]["from"] if "namespaceSelector" in peer} for p in POLICIES}


def _flows():
    endpoints = dict(line.split("=", 1) for line in (ROOT / "platform/config/endpoints/endpoints.env").read_text().splitlines()
                     if "=" in line and not line.startswith("#"))
    for path in [*(ROOT / "services").rglob("*.yaml"), *(ROOT / "platform").rglob("*.yaml"), ROOT / "portals/deploy/portals.yaml"]:
        if SKIP & set(path.relative_to(ROOT).parts):
            continue
        kustomization = path.parent / "kustomization.yaml"
        shared = re.search(r"^namespace:\s*([\w-]+)", kustomization.read_text(), re.M) if kustomization.exists() else None
        for doc in path.read_text().split("\n---"):
            own = shared or re.search(r"^  namespace:\s*([\w-]+)", doc, re.M)
            if not own:
                continue
            body = "\n".join(line for line in doc.splitlines() if not line.strip().startswith("#"))
            if "shared-endpoints" in body:
                body += "\n".join(endpoints.get(key, "") for key in re.findall(r"key:\s*([A-Z_]+)", body))
            for target in HOST.findall(body):
                if target != own.group(1):
                    yield own.group(1), target, path.name


def test_every_manifest_flow_into_a_protected_namespace_is_allowed():
    allowed = _allowed()
    flows = {f for f in _flows() if f[1] in allowed}
    assert len({f[:2] for f in flows}) >= 4, "the scan found too little to mean anything"
    assert [f for f in flows if f[0] not in allowed[f[1]]] == []


def test_policies_cover_all_pods_and_only_restrict_ingress():
    assert {p["metadata"]["namespace"] for p in POLICIES} == {"identity", "api-gateway", "data-services", "feature-registry"}
    for policy in POLICIES:
        assert policy["spec"]["podSelector"] == {} and policy["spec"]["policyTypes"] == ["Ingress"]
        assert {"podSelector": {}} in policy["spec"]["ingress"][0]["from"]


def test_whatever_the_portals_may_call_also_lets_them_in():
    portals = [d for d in yaml.safe_load_all((ROOT / "portals/deploy/portals.yaml").read_text()) if d and d["kind"] == "NetworkPolicy"]
    egress = {peer["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"]
              for policy in portals for rule in policy["spec"].get("egress", []) for peer in rule.get("to", [])
              if "namespaceSelector" in peer}
    allowed = _allowed()
    assert all("portals" in allowed[ns] for ns in egress if ns in allowed)
