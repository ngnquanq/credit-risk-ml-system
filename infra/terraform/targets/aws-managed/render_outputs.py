#!/usr/bin/env python3
"""Turn `terraform output -json` of target aws-managed into the kustomize inputs of platform/targets/aws-managed.

  terraform output -json | render_outputs.py --env test --out-dir platform/targets/aws-managed/rendered \
                                             --eks-oss-out-dir platform/targets/eks-oss/rendered

Writes into --out-dir (the managed-service parts):
  target-config.env           public values: RDS, MSK and ElastiCache endpoints, replication factor
  managed-endpoints/          Component: Kafka (test and prod) and, in prod, PostgreSQL and Redis keys of shared-endpoints,
                              and the Feast feature_store.yaml with the ElastiCache endpoint (prod)
  ops-postgres/               prod, Component: Service ops-postgres as ExternalName to the RDS address
  cdc-config/                 Component: Debezium settings (replication factor; prod also CDC_REPLICATION_MODE=rds and TLS)
  kafka-topics/               Component: replication factor of the topic bootstrap Job

--eks-oss-out-dir (optional) also renders the S3 (object storage), KMS, IRSA and ECR parts with the unchanged renderer of target eks-oss
(shared-endpoints, api-config, irsa, ecr-images): the overlays here reference the eks-oss overlays, which read them.
No secret is read or written. The directories are generated; they are not committed.

Test: only Kafka points at the managed service (the AWS Emulator MSK, one broker). RDS and ElastiCache are Terraform-only
there, so the PostgreSQL and Redis keys keep their in-cluster values (docs/03-handoff/aws-emulator-compatibility.md).
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import shutil
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
EKS_OSS_RENDERER = HERE.parent / "eks-oss" / "render_outputs.py"
FEAST_STORE_CONFIG = HERE.parents[3] / "services" / "feature-store" / "deploy" / "feast-store-config.yaml"
FEAST_REDIS_HOST_IN_CLUSTER = "feast-redis:6379"
RDS_CA_BUNDLE = HERE / "rds-global-bundle.pem"


def _load_eks_oss():
    spec = importlib.util.spec_from_file_location("eks_oss_render_outputs", EKS_OSS_RENDERER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


eks_oss = _load_eks_oss()


def _value(outputs: dict, name: str, default=None):
    return eks_oss._value(outputs, name, default)


def render_config(outputs: dict, env: str) -> str:
    bootstrap = _value(outputs, "msk_bootstrap_brokers_sasl_scram")
    if not bootstrap:
        raise ValueError("outputs have no msk_bootstrap_brokers_sasl_scram")
    lines = [
        f"KAFKA_BOOTSTRAP_SERVERS={bootstrap}",
        f"TOPIC_REPLICATION_FACTOR={_value(outputs, 'msk_replication_factor', 1)}",
        f"TOPIC_MIN_INSYNC_REPLICAS={_value(outputs, 'msk_min_insync_replicas', 1)}",
        f"RDS_ADDRESS={_value(outputs, 'rds_address', '')}",
        f"RDS_PORT={_value(outputs, 'rds_port', 5432)}",
        f"RDS_DB_NAME={_value(outputs, 'rds_db_name', 'operations')}",
        f"REDIS_PRIMARY_ENDPOINT={_value(outputs, 'redis_primary_endpoint', '')}",
        f"REDIS_PORT={_value(outputs, 'redis_port', 6379)}",
    ]
    if env == "prod":
        for key in ("rds_address", "redis_primary_endpoint"):
            if not _value(outputs, key):
                raise ValueError(f"env prod needs the {key} output")
    return "\n".join(lines) + "\n"


def _kv(text: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in text.splitlines() if line)


def _store_config_patch(host: str, port: str) -> str:
    """The Feast feature_store.yaml of the repository with the in-cluster Redis address replaced (not a copy kept here)."""
    original = FEAST_STORE_CONFIG.read_text()
    if FEAST_REDIS_HOST_IN_CLUSTER not in original:
        raise ValueError(f"{FEAST_STORE_CONFIG} no longer holds {FEAST_REDIS_HOST_IN_CLUSTER}; update render_outputs.py")
    doc = yaml.safe_load(original)
    text = doc["data"]["feature_store.yaml"].replace(FEAST_REDIS_HOST_IN_CLUSTER, f"{host}:{port}")
    indented = "\n".join(f"      {row}" if row else "" for row in text.rstrip("\n").splitlines())
    return "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: feast-store-config\ndata:\n  feature_store.yaml: |\n" + indented


def render_managed_endpoints(config: dict[str, str], env: str) -> str:
    data = {"KAFKA_BOOTSTRAP_SERVERS": config["KAFKA_BOOTSTRAP_SERVERS"]}
    patches = []
    if env == "prod":
        data["OPS_DB_HOST"] = config["RDS_ADDRESS"]
        data["FEAST_REDIS_HOST"] = config["REDIS_PRIMARY_ENDPOINT"]
    patches.append(("{kind: ConfigMap, name: shared-endpoints}", eks_oss._config_map_patch("shared-endpoints", data)))
    # The Knative Kafka resources take the broker list in a spec field that the scoring kustomization fills from the in-cluster
    # shared-endpoints before this Component applies, so it is set here again (a no-op where there is no such resource).
    brokers = [b.strip() for b in config["KAFKA_BOOTSTRAP_SERVERS"].split(",") if b.strip()]
    servers = "\n".join(f"    - {b}" for b in brokers)
    for kind in ("KafkaSource", "KafkaSink"):
        patches.append((f"{{kind: {kind}}}", f"- op: replace\n  path: /spec/bootstrapServers\n  value:\n{servers}"))
    if env == "prod":
        patches.append(("{kind: ConfigMap, name: feast-store-config}", _store_config_patch(config["REDIS_PRIMARY_ENDPOINT"], config["REDIS_PORT"])))
    return eks_oss._component(patches)


def render_ops_postgres(config: dict[str, str]) -> tuple[str, str]:
    return (
        "apiVersion: kustomize.config.k8s.io/v1alpha1\nkind: Component\nresources:\n  - service.yaml\n"
    ), (
        "# The CDC role Job connects to the host name ops-postgres (platform/storage/operational-db/cdc-role-job.yaml): it resolves to RDS.\n"
        "apiVersion: v1\nkind: Service\nmetadata:\n  name: ops-postgres\n  namespace: data-services\nspec:\n"
        f"  type: ExternalName\n  externalName: {config['RDS_ADDRESS']}\n"
    )


def render_cdc_config(config: dict[str, str], env: str) -> str:
    rf = config["TOPIC_REPLICATION_FACTOR"]
    data = {
        "CONFIG_STORAGE_REPLICATION_FACTOR": rf,
        "OFFSET_STORAGE_REPLICATION_FACTOR": rf,
        "STATUS_STORAGE_REPLICATION_FACTOR": rf,
    }
    if env == "prod":
        data["CDC_REPLICATION_MODE"] = "rds"
        # Keep RDS trust separate from the MSK trust root. verify-full checks the CA and endpoint hostname.
        data["CDC_DB_SSLMODE"] = "verify-full"
        data["CDC_DB_SSLROOTCERT"] = "/etc/aws-rds-ca/global-bundle.pem"
        data["OPS_DB_PORT"] = config["RDS_PORT"]
    patches = [("{kind: ConfigMap, name: cdc-config}", eks_oss._config_map_patch("cdc-config", data))]
    if env == "prod":
        checksum = hashlib.sha256(RDS_CA_BUNDLE.read_bytes()).hexdigest()
        component = eks_oss._component(patches + [(
            "{kind: Deployment, name: debezium-connect}",
            "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: debezium-connect\nspec:\n  template:\n    metadata:\n      annotations:\n        checksum/aws-rds-ca: " + checksum,
        )])
        component += (
            "configMapGenerator:\n"
            "  - name: aws-rds-ca\n"
            "    files:\n"
            "      - global-bundle.pem\n"
            "    options:\n"
            "      disableNameSuffixHash: true\n"
        )
    else:
        component = eks_oss._component(patches)
    return component


def render_kafka_topics(config: dict[str, str]) -> str:
    body = (
        "- op: add\n  path: /spec/template/spec/containers/0/env/-\n"
        f"  value: {{name: TOPIC_REPLICATION_FACTOR, value: \"{config['TOPIC_REPLICATION_FACTOR']}\"}}"
    )
    return eks_oss._component([("{kind: Job, name: kafka-create-topics}", body)])


def render(outputs: dict, env: str) -> dict[str, str]:
    if env not in ("test", "prod"):
        raise ValueError("env must be test or prod")
    config_text = render_config(outputs, env)
    config = _kv(config_text)
    files = {
        "target-config.env": config_text,
        "managed-endpoints/kustomization.yaml": render_managed_endpoints(config, env),
        "cdc-config/kustomization.yaml": render_cdc_config(config, env),
        "kafka-topics/kustomization.yaml": render_kafka_topics(config),
    }
    if env == "prod":
        files["cdc-config/global-bundle.pem"] = RDS_CA_BUNDLE.read_text()
        kustomization, service = render_ops_postgres(config)
        files["ops-postgres/kustomization.yaml"] = kustomization
        files["ops-postgres/service.yaml"] = service
    return files


def write(files: dict[str, str], out: Path, stale: tuple[str, ...]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for name in stale:
        if f"{name}/kustomization.yaml" not in files and (out / name).is_dir():
            shutil.rmtree(out / name)  # a test render must not leave prod components behind
    for name, text in files.items():
        (out / name).parent.mkdir(parents=True, exist_ok=True)
        (out / name).write_text(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--env", choices=["test", "prod"], required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--eks-oss-out-dir", help="also render the S3, KMS, IRSA and ECR components for the eks-oss overlays this target references")
    parser.add_argument("--input", default="-", help="terraform output -json file (default: stdin)")
    args = parser.parse_args(argv)
    raw = sys.stdin.read() if args.input == "-" else Path(args.input).read_text()
    outputs = json.loads(raw)
    files = render(outputs, args.env)
    write(files, Path(args.out_dir), ("ops-postgres",))
    (Path(args.out_dir) / "provenance.json").write_text(eks_oss.provenance(raw, args.env, "aws-managed", "s3"))
    print(f"wrote {', '.join(sorted(files))} to {args.out_dir}")
    if args.eks_oss_out_dir:
        eks_files = eks_oss.render(outputs, args.env, object_store="s3")
        write(eks_files, Path(args.eks_oss_out_dir), ("irsa", "ecr-images"))
        (Path(args.eks_oss_out_dir) / "provenance.json").write_text(eks_oss.provenance(raw, args.env, "aws-managed", "s3"))
        print(f"wrote {', '.join(sorted(eks_files))} to {args.eks_oss_out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
