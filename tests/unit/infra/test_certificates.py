"""Internal CA and login-host certificate (W1, ADR-0022): algorithm, lifetimes, issuer chain and the make wiring."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
ISSUERS = ROOT / "platform/foundation/certificates/issuers"


def _docs(path: Path) -> dict[str, dict]:
    return {d["metadata"]["name"]: d for d in yaml.safe_load_all(path.read_text()) if d}


def _hours(value: str) -> int:
    assert value.endswith("h")
    return int(value[:-1])


def test_issuers_form_a_chain_bootstrap_to_root_to_ca_issuer():
    docs = _docs(ISSUERS / "issuers.yaml")
    bootstrap, root, ca = docs["crs-selfsigned-bootstrap"], docs["crs-internal-ca-root"], docs["crs-internal-ca"]
    assert bootstrap["kind"] == "ClusterIssuer" and bootstrap["spec"] == {"selfSigned": {}}
    assert root["kind"] == "Certificate" and root["metadata"]["namespace"] == "cert-manager" and root["spec"]["isCA"] is True
    assert root["spec"]["issuerRef"]["name"] == "crs-selfsigned-bootstrap"
    assert ca["kind"] == "ClusterIssuer" and ca["spec"]["ca"]["secretName"] == root["spec"]["secretName"]


def test_root_ca_is_ecdsa_p256_for_two_years_renewed_sixty_days_early():
    root = _docs(ISSUERS / "issuers.yaml")["crs-internal-ca-root"]["spec"]
    assert root["privateKey"]["algorithm"] == "ECDSA" and root["privateKey"]["size"] == 256
    assert _hours(root["duration"]) == 2 * 365 * 24
    assert _hours(root["renewBefore"]) == 60 * 24


def test_login_certificate_is_ecdsa_p256_90_days_renewed_30_days_early_from_the_internal_ca():
    spec = _docs(ROOT / "platform/foundation/identity/03-certificate.yaml")["auth-tls"]["spec"]
    assert spec["privateKey"]["algorithm"] == "ECDSA" and spec["privateKey"]["size"] == 256
    assert spec["privateKey"]["rotationPolicy"] == "Always"
    assert _hours(spec["duration"]) == 90 * 24 and _hours(spec["renewBefore"]) == 30 * 24
    assert spec["issuerRef"] == {"name": "crs-internal-ca", "kind": "ClusterIssuer", "group": "cert-manager.io"}
    assert spec["secretName"] == "auth-tls" and "server auth" in spec["usages"]


def test_issuer_kustomization_lists_the_issuer_file():
    k = yaml.safe_load((ISSUERS / "kustomization.yaml").read_text())
    assert k["resources"] == ["issuers.yaml"]


def test_make_creates_the_ca_before_keycloak_and_waits_for_it():
    make = (ROOT / "make/security.mk").read_text()
    assert re.search(r"^k8s-identity: .*\bk8s-certificates\b", make, re.M)
    assert re.search(r"^k8s-certificates: k8s-cert-manager", make, re.M)
    block = make.split("k8s-certificates: k8s-cert-manager", 1)[1].split("\n\n", 1)[0]
    assert "issuers/" in block and "condition=Ready" in block and "clusterissuer/crs-internal-ca" in block


def test_lab_script_no_longer_makes_its_own_certificate():
    text = (ROOT / "scripts/lab/api_flow_identity.sh").read_text()
    assert "openssl req" not in text and "-newkey" not in text
    assert "certificate/auth-tls" in text and "ca.crt" in text
