"""Portal OIDC client secrets are read-only files, not environment variables (O2, as the API's PII keys)."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]


def _deployments():
    docs = yaml.safe_load_all((ROOT / "portals/deploy/portals.yaml").read_text())
    return [d for d in docs if d and d["kind"] == "Deployment" and d["metadata"]["name"].endswith("-portal")]


def test_both_portals_read_the_client_secret_from_a_read_only_file():
    portals = _deployments()
    assert {d["metadata"]["name"] for d in portals} == {"applicant-portal", "staff-portal"}
    for deployment in portals:
        pod = deployment["spec"]["template"]["spec"]
        container = pod["containers"][0]
        env = {e["name"]: e for e in container["env"]}
        assert "OIDC_CLIENT_SECRET" not in env, "the secret must not be in the environment"
        path = env["OIDC_CLIENT_SECRET_FILE"]["value"]
        mount = next(m for m in container["volumeMounts"] if path.startswith(m["mountPath"] + "/"))
        assert mount["readOnly"] is True
        volume = next(v for v in pod["volumes"] if v["name"] == mount["name"])
        assert volume["secret"]["secretName"] == "portal-secrets"
        assert volume["secret"]["defaultMode"] <= 0o440
        key = deployment["metadata"]["name"]
        assert volume["secret"]["items"] == [{"key": key, "path": path.rsplit("/", 1)[1]}]
        assert pod["securityContext"]["fsGroup"] == 1001 and container["securityContext"]["readOnlyRootFilesystem"] is True
