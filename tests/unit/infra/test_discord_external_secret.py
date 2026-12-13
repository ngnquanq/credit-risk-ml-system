import shutil
import subprocess
from pathlib import Path

import yaml
from tools import requires_tool

ROOT = Path(__file__).resolve().parents[3]
COMPONENT = ROOT / "platform/foundation/external-secrets/components/drift-discord"


@requires_tool("kubectl")
def test_discord_external_secret_component_renders(tmp_path):
    shutil.copytree(COMPONENT, tmp_path / COMPONENT.name)
    (tmp_path / "kustomization.yaml").write_text(
        "apiVersion: kustomize.config.k8s.io/v1beta1\n"
        "kind: Kustomization\n"
        "components: [drift-discord]\n"
    )
    rendered = subprocess.check_output(["kubectl", "kustomize", str(tmp_path)], text=True)
    secret = yaml.safe_load(rendered)
    assert secret["kind"] == "ExternalSecret"
    assert secret["metadata"] == {"name": "drift-discord", "namespace": "monitoring"}
    assert secret["spec"]["secretStoreRef"] == {"name": "aws-secretsmanager", "kind": "ClusterSecretStore"}
    assert secret["spec"]["target"] == {"name": "drift-discord", "creationPolicy": "Owner"}
    assert secret["spec"]["dataFrom"] == [{"extract": {"key": "crs/monitoring/drift-discord"}}]
    assert not secret["spec"].get("data")  # A URL-only store entry can sync without a mention property.


def test_no_manifest_contains_a_literal_discord_webhook_url():
    manifests = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--",
         "*.yaml", "*.yml", "*.yaml.template", "*.yml.template"], cwd=ROOT, text=True,
    ).split("\0")
    leaked = [name for name in manifests if name and (ROOT / name).is_file()
              and "discord.com/api/webhooks" in (ROOT / name).read_text(encoding="utf-8").lower()]
    assert not leaked, f"Discord webhook URL in {', '.join(leaked)}"
