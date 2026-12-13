#!/usr/bin/env python3
"""Turn `terraform output -json` of target eks-oss into the kustomize inputs of platform/targets/eks-oss.

  terraform output -json | render_outputs.py --env test --out-dir platform/targets/eks-oss/rendered

Writes into --out-dir:
  target-config.env           public values: region, KMS aliases and, only for object_store s3, the S3 endpoint and bucket names
  shared-endpoints/           Component: object-store keys of the shared-endpoints ConfigMap
  api-config/                 Component: document storage and PII key provider (kms) settings of the API
  irsa/                       prod only, Component: eks.amazonaws.com/role-arn annotation per ServiceAccount
  ecr-images/                 prod only, Component: first-party images renamed to the ECR repositories
No secret is read or written. The directory is generated; it is not committed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

PII_ALIAS = "kms1"


def _value(outputs: dict, name: str, default=None):
    item = outputs.get(name)
    if item is None:
        return default
    return item["value"] if isinstance(item, dict) and "value" in item else item


OBJECT_STORES = ("minio", "s3")


def render_config(outputs: dict, env: str, object_store: str = "minio") -> str:
    """Public values of the target. ``object_store`` is where the object storage lives: ``minio`` (target eks-oss: every
    component self-managed, in-cluster MinIO, nothing rendered for it) or ``s3`` (target aws-managed: S3, the emulator's
    in test). KMS and Secrets Manager are AWS services in both, so the emulator endpoint is kept for them in test."""
    if object_store not in OBJECT_STORES:
        raise ValueError(f"object_store must be one of {OBJECT_STORES}")
    region = _value(outputs, "region", "us-east-1")
    buckets = _value(outputs, "bucket_names", {})
    aliases = _value(outputs, "kms_aliases", {})
    emulator = _value(outputs, "emulator_endpoint", "") or ""
    if env == "test":
        if not emulator:
            raise ValueError("env test needs the emulator_endpoint output (test.tfvars)")
        endpoint = emulator.rstrip("/")
    else:
        endpoint = f"https://s3.{region}.amazonaws.com"
    host_port = endpoint.split("://", 1)[1] + ("" if ":" in endpoint.split("://", 1)[1] else ":443")
    lines = [
        f"AWS_REGION={region}",
        f"AWS_DEFAULT_REGION={region}",
        f"CLUSTER_NAME={_value(outputs, 'cluster_name', '')}",
    ]
    if env == "test":
        lines.append(f"AWS_ENDPOINT_URL={endpoint}")  # KMS and Secrets Manager
    if object_store == "s3":
        lines += [f"S3_ENDPOINT_URL={endpoint}", f"S3_HOST_PORT={host_port}", "S3_SECURE=true"]
        for purpose in sorted(buckets):
            lines.append(f"BUCKET_{purpose.upper().replace('-', '_')}={buckets[purpose]}")
    pii = aliases.get("pii-kek")
    if not pii:
        raise ValueError("kms_aliases has no pii-kek")
    lines.append(f"KMS_ALIAS_PII={pii}")
    lines.append(f"APP_PII_KMS_KEYS={PII_ALIAS}:{pii}")
    if object_store == "s3":
        # Keys of the shared-endpoints ConfigMap that name an object store (platform/config/endpoints/endpoints.env).
        lines += [
            f"SERVING_MINIO_URL={endpoint}",
            f"DATA_MINIO_ENDPOINT={host_port}",
            f"MODEL_REGISTRY_MINIO_URL={endpoint}",
            f"TRAINING_MINIO_URL={endpoint}",
        ]
    return "\n".join(lines) + "\n"


def _component(patches: list[tuple[str, str]], images: list[tuple[str, str]] | None = None) -> str:
    """A kustomize Component whose patches are inline, so the overlays need no file outside their own tree."""
    lines = ["apiVersion: kustomize.config.k8s.io/v1alpha1", "kind: Component"]
    if images:
        lines.append("images:")
        for name, new_name in images:
            lines.append(f"  - {{name: {name}, newName: {new_name}}}")
    if not patches and not images:
        lines.append("patches: []   # nothing to override: the base's in-cluster MinIO addresses stand")
    if patches:
        lines.append("patches:")
        for target, body in patches:
            lines.append(f"  - target: {target}")
            lines.append("    patch: |-")
            lines += [f"      {row}" if row else "" for row in body.splitlines()]
    return "\n".join(lines) + "\n"


def _config_map_patch(name: str, data: dict[str, str]) -> str:
    rows = ["apiVersion: v1", "kind: ConfigMap", "metadata:", f"  name: {name}", "data:"]
    rows += [f'  {key}: "{value}"' for key, value in data.items()]
    return "\n".join(rows)


def _kv(config_text: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in config_text.splitlines() if line)


def render_shared_endpoints(config: dict[str, str]) -> str:
    """Object-store keys of shared-endpoints. Target eks-oss keeps the in-cluster MinIO addresses of the base
    (platform/config/endpoints), so there is nothing to patch; target aws-managed points every key at S3."""
    keys = ("SERVING_MINIO_URL", "DATA_MINIO_ENDPOINT", "MODEL_REGISTRY_MINIO_URL", "TRAINING_MINIO_URL")
    if keys[0] not in config:
        return _component([])
    return _component([("{kind: ConfigMap, name: shared-endpoints}", _config_map_patch("shared-endpoints", {k: config[k] for k in keys}))])


def render_api_config(config: dict[str, str], env: str) -> str:
    data = {
        "APP_PII_KEY_PROVIDER": "kms",
        "APP_PII_KMS_KEYS": config["APP_PII_KMS_KEYS"],
        "AWS_REGION": config["AWS_REGION"],
    }
    if "S3_ENDPOINT_URL" in config:  # documents in S3 (aws-managed); otherwise the base's MinIO settings stand
        data.update({"APP_MINIO_SECURE": "true", "APP_MINIO_REGION": config["AWS_REGION"],
                     "APP_MINIO_PUBLIC_URL": config["S3_ENDPOINT_URL"]})
    if env == "test":
        data["AWS_ENDPOINT_URL"] = config["AWS_ENDPOINT_URL"]
    return _component([("{kind: ConfigMap, name: api-config}", _config_map_patch("api-config", data))])


def render_irsa(outputs: dict) -> str:
    roles = _value(outputs, "irsa_role_arns", {})
    accounts = _value(outputs, "irsa_service_accounts", {})
    patches = []
    for key in sorted(roles):
        namespace, _, name = accounts[key].partition("/")
        if key == "ops-db":  # created by the CloudNativePG operator from the Cluster, so the annotation goes on the Cluster
            body = (
                "- op: add\n  path: /spec/serviceAccountTemplate\n  value:\n    metadata:\n"
                f"      annotations:\n        eks.amazonaws.com/role-arn: {roles[key]}"
            )
            patches.append((f"{{group: postgresql.cnpg.io, kind: Cluster, name: {name}}}", body))
            continue
        body = (
            "apiVersion: v1\nkind: ServiceAccount\nmetadata:\n"
            f"  name: {name}\n  namespace: {namespace}\n"
            f"  annotations:\n    eks.amazonaws.com/role-arn: {roles[key]}"
        )
        patches.append((f"{{kind: ServiceAccount, name: {name}}}", body))
    return _component(patches)


def render_ecr_images(outputs: dict) -> str:
    urls = _value(outputs, "ecr_repository_urls", {})
    mapping = {
        "ngnquanq/credit-risk-api": "credit-risk-api",
        "ngnquanq/credit-risk-consumers": "credit-risk-consumers",
        "flink-pyflink": "flink-pyflink",
        "dbt-clickhouse": "dbt-clickhouse",
        "ngnquanq/feast-repo": "feast-repo",
        "crs/promoter": "promoter",
        "dev.local/crs/scoring": "scoring",
        "crs/model-monitoring": "model-monitoring",
    }
    return _component([], [(src, urls[repo]) for src, repo in mapping.items() if repo in urls])


def render(outputs: dict, env: str, object_store: str = "minio") -> dict[str, str]:
    if env not in ("test", "prod"):
        raise ValueError("env must be test or prod")
    config_text = render_config(outputs, env, object_store)
    config = _kv(config_text)
    files = {
        "target-config.env": config_text,
        "shared-endpoints/kustomization.yaml": render_shared_endpoints(config),
        "api-config/kustomization.yaml": render_api_config(config, env),
    }
    if env == "prod":
        files["irsa/kustomization.yaml"] = render_irsa(outputs)
        files["ecr-images/kustomization.yaml"] = render_ecr_images(outputs)
    return files


def provenance(raw_outputs: str, env: str, rendered_for: str, object_store: str) -> str:
    """Which target, environment and Terraform output a render directory came from; checked before an apply."""
    digest = hashlib.sha256(raw_outputs.encode("utf-8")).hexdigest()
    return json.dumps({"rendered_for": rendered_for, "env": env, "object_store": object_store,
                       "terraform_outputs_sha256": digest}, indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--env", choices=["test", "prod"], required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--input", default="-", help="terraform output -json file (default: stdin)")
    args = parser.parse_args(argv)
    raw = sys.stdin.read() if args.input == "-" else Path(args.input).read_text()
    files = render(json.loads(raw), args.env)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for stale in ("irsa", "ecr-images"):
        if f"{stale}/kustomization.yaml" not in files and (out / stale).is_dir():
            shutil.rmtree(out / stale)  # a test render must not leave prod components behind
    for name, text in files.items():
        (out / name).parent.mkdir(parents=True, exist_ok=True)
        (out / name).write_text(text)
    (out / "provenance.json").write_text(provenance(raw, args.env, "eks-oss", "minio"))
    print(f"wrote {', '.join(sorted(files))} to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
