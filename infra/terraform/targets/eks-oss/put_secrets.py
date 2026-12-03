#!/usr/bin/env python3
"""Write the values of the platform Secrets into AWS Secrets Manager (PutSecretValue), from env files or the environment.

Secrets Manager holds one JSON object per secret, `crs/<namespace>/<secret>`, with exactly the keys the ExternalSecrets in
platform/foundation/external-secrets/secret-mappings read. Terraform creates the empty containers (module secrets); this
script fills them, so values never reach Terraform state.

  put_secrets.py --env-file ~/crs-lab.env                      # dry run: lists what would be written
  put_secrets.py --env-file ~/crs-lab.env --apply              # writes
  put_secrets.py --env-file .env --emulator-credentials FILE --apply   # target aws-managed in test only: S3 key pairs become the emulator's

Target eks-oss keeps its objects in in-cluster MinIO, so it never passes --emulator-credentials: the S3-style secrets then hold
the MinIO keys of the env files, one set per bucket owner.

Never prints a value. A secret whose source variables are missing is skipped and the variable names are listed.
Endpoint and CA: AWS_ENDPOINT_URL and AWS_CA_BUNDLE (boto3 reads both); unset means real AWS.
"""
from __future__ import annotations

import argparse
import configparser
import json
import os
import sys
from pathlib import Path

# secret -> {key in the JSON object: source environment variable}
SOURCES: dict[str, dict[str, str]] = {
    "data-services/db-secrets": {"POSTGRES_PASSWORD": "OPS_DB_PASSWORD"},
    "data-services/minio-root-credentials": {"MINIO_ROOT_USER": "MINIO_ACCESS_KEY", "MINIO_ROOT_PASSWORD": "MINIO_SECRET_KEY"},
    "data-services/cdc-db-secrets": {"CDC_DB_PASSWORD": "CDC_DB_PASSWORD"},
    "data-services/ops-db-credentials": {"username": "OPS_DB_USER", "password": "OPS_DB_PASSWORD"},
    "data-services/kafka-client-credentials": {"KAFKA_SASL_USERNAME": "KAFKA_SASL_USERNAME", "KAFKA_SASL_PASSWORD": "KAFKA_SASL_PASSWORD"},
    "api-gateway/api-secrets": {
        "OPS_DB_PASSWORD": "OPS_DB_PASSWORD", "MINIO_ACCESS_KEY": "MINIO_ACCESS_KEY", "MINIO_SECRET_KEY": "MINIO_SECRET_KEY",
        "APP_PII_KEKS": "APP_PII_KEKS", "APP_PII_HMAC_KEY": "APP_PII_HMAC_KEY",
    },
    "api-gateway/audit-secrets": {"verifier-dsn": "APP_AUDIT_DATABASE_URL"},
    "api-gateway/kafka-client-credentials": {"KAFKA_SASL_USERNAME": "KAFKA_SASL_USERNAME", "KAFKA_SASL_PASSWORD": "KAFKA_SASL_PASSWORD"},
    "model-serving/model-serving-minio-credentials": {"AWS_ACCESS_KEY_ID": "MINIO_ACCESS_KEY", "AWS_SECRET_ACCESS_KEY": "MINIO_SECRET_KEY"},
    "model-serving/triton-models-reader": {"AWS_ACCESS_KEY_ID": "TRITON_READER_ACCESS_KEY", "AWS_SECRET_ACCESS_KEY": "TRITON_READER_SECRET_KEY"},
    "model-serving/promoter-storage-writer": {"AWS_ACCESS_KEY_ID": "PROMOTER_WRITER_ACCESS_KEY", "AWS_SECRET_ACCESS_KEY": "PROMOTER_WRITER_SECRET_KEY"},
    "kserve/feast-registry-reader": {"AWS_ACCESS_KEY_ID": "FEAST_READER_ACCESS_KEY", "AWS_SECRET_ACCESS_KEY": "FEAST_READER_SECRET_KEY"},
    "kserve/model-bundles-reader": {"AWS_ACCESS_KEY_ID": "BUNDLE_READER_ACCESS_KEY", "AWS_SECRET_ACCESS_KEY": "BUNDLE_READER_SECRET_KEY"},
    "kserve/monitoring-clickhouse-reader": {"CLICKHOUSE_USER": "MONITORING_CH_USER", "CLICKHOUSE_PASSWORD": "MONITORING_CH_PASSWORD"},
    "kserve/knative-kafka-auth": {
        "protocol": "KNATIVE_KAFKA_PROTOCOL", "sasl.mechanism": "KNATIVE_KAFKA_SASL_MECHANISM", "user": "KAFKA_SASL_USERNAME",
        "password": "KAFKA_SASL_PASSWORD", "ca.crt": "KNATIVE_KAFKA_CA_CRT",
    },
    "feature-registry/feast-registry-writer": {"AWS_ACCESS_KEY_ID": "FEAST_WRITER_ACCESS_KEY", "AWS_SECRET_ACCESS_KEY": "FEAST_WRITER_SECRET_KEY"},
    "feature-registry/feast-redis-auth": {"FEAST_REDIS_PASSWORD": "FEAST_REDIS_PASSWORD"},
    "feature-registry/feast-redis-server-auth": {"password": "FEAST_REDIS_PASSWORD"},
    "feature-registry/kafka-client-credentials": {"KAFKA_SASL_USERNAME": "KAFKA_SASL_USERNAME", "KAFKA_SASL_PASSWORD": "KAFKA_SASL_PASSWORD"},
    "identity/keycloak-admin": {"username": "KEYCLOAK_ADMIN_USER", "password": "KEYCLOAK_ADMIN_PASSWORD"},
    "identity/keycloak-db-credentials": {"username": "KEYCLOAK_DB_USER", "password": "KEYCLOAK_DB_PASSWORD"},
    "identity/keycloak-clients": {
        "staff-portal": "STAFF_PORTAL_CLIENT_SECRET", "applicant-portal": "APPLICANT_PORTAL_CLIENT_SECRET",
        "decision-recorder": "DECISION_RECORDER_CLIENT_SECRET",
        "superset": "SUPERSET_CLIENT_SECRET",
    },
    "portals/portal-secrets": {"staff-portal": "STAFF_PORTAL_CLIENT_SECRET", "applicant-portal": "APPLICANT_PORTAL_CLIENT_SECRET"},
}

# Defaults of values the Makefile targets write as literals (not secrets, but part of the same Secret).
LITERALS: dict[str, str] = {
    "OPS_DB_USER": "ops_admin",
    "KEYCLOAK_ADMIN_USER": "admin",
    "KEYCLOAK_DB_USER": "keycloak",
    "MONITORING_CH_USER": "monitoring_reader",
}

# Test environment: every key pair that opens an S3 bucket is replaced by the emulator's one key pair (it does not
# evaluate IAM policies, so one pair opens everything; prod uses IRSA and none of these Secrets).
S3_SECRETS_ALL_KEYS = {
    "model-serving/model-serving-minio-credentials", "model-serving/triton-models-reader", "model-serving/promoter-storage-writer",
    "kserve/feast-registry-reader", "kserve/model-bundles-reader", "feature-registry/feast-registry-writer",
}


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def read_emulator_credentials(path: Path) -> tuple[str, str]:
    parser = configparser.ConfigParser()
    parser.read(path)
    section = parser["default"] if "default" in parser else parser[parser.sections()[0]]
    return section["aws_access_key_id"], section["aws_secret_access_key"]


def build_payloads(env: dict[str, str], emulator_keys: tuple[str, str] | None = None):
    """Return ({secret: json text}, {secret: [missing variable names]}). Values stay inside the JSON text."""
    merged = {**LITERALS, **env}
    payloads: dict[str, str] = {}
    missing: dict[str, list[str]] = {}
    for secret, mapping in SOURCES.items():
        obj: dict[str, str] = {}
        absent: list[str] = []
        for key, var in mapping.items():
            if emulator_keys and (
                (secret in S3_SECRETS_ALL_KEYS and key == "AWS_ACCESS_KEY_ID")
                or (secret == "api-gateway/api-secrets" and key == "MINIO_ACCESS_KEY")
            ):
                obj[key] = emulator_keys[0]
            elif emulator_keys and (
                (secret in S3_SECRETS_ALL_KEYS and key == "AWS_SECRET_ACCESS_KEY")
                or (secret == "api-gateway/api-secrets" and key == "MINIO_SECRET_KEY")
            ):
                obj[key] = emulator_keys[1]
            elif merged.get(var):
                obj[key] = merged[var]
            else:
                absent.append(var)
        if absent:
            missing[secret] = absent
        else:
            payloads[secret] = json.dumps(obj, sort_keys=True)
    return payloads, missing


def apply_s3_secrets_to_cluster(payloads: dict[str, str]) -> None:
    """kubectl apply of the Secrets that hold an S3 key pair, with the values from the payloads (never printed)."""
    import subprocess

    names = sorted(S3_SECRETS_ALL_KEYS | {"api-gateway/api-secrets"})
    for secret in names:
        if secret not in payloads:
            print(f"skipped  {secret}: no payload")
            continue
        namespace, name = secret.split("/")
        args = ["kubectl", "create", "secret", "generic", name, "-n", namespace, "--dry-run=client", "-o", "yaml"]
        for key, value in json.loads(payloads[secret]).items():
            args.append(f"--from-literal={key}={value}")
        manifest = subprocess.run(args, capture_output=True, text=True, check=True).stdout
        subprocess.run(["kubectl", "apply", "-f", "-"], input=manifest, text=True, capture_output=True, check=True)
        print(f"applied  {secret}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--env-file", action="append", default=[], help="KEY=VALUE file; repeatable; the process environment fills the rest")
    parser.add_argument("--emulator-credentials", help="target aws-managed, test only: emulator credentials file; S3 key pairs use it (never for eks-oss, whose objects are in MinIO)")
    parser.add_argument("--region", default=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"))
    parser.add_argument("--apply", action="store_true", help="write (default is a dry run)")
    parser.add_argument(
        "--s3-secrets-to-cluster", action="store_true",
        help="test fallback while External Secrets Operator cannot run: apply the S3 key-pair Kubernetes Secrets (and api-secrets) "
             "directly with kubectl; needs --emulator-credentials and --apply",
    )
    args = parser.parse_args(argv)

    env = dict(os.environ)
    for item in args.env_file:
        env.update(parse_env_file(Path(item).expanduser()))
    emulator_keys = read_emulator_credentials(Path(args.emulator_credentials).expanduser()) if args.emulator_credentials else None
    payloads, missing = build_payloads(env, emulator_keys)

    if args.s3_secrets_to_cluster:
        if not (args.apply and emulator_keys):
            parser.error("--s3-secrets-to-cluster needs --apply and --emulator-credentials")
        apply_s3_secrets_to_cluster(payloads)
        return 0

    client = None
    if args.apply:
        import boto3

        client = boto3.client("secretsmanager", region_name=args.region)
    written = 0
    for secret, text in sorted(payloads.items()):
        keys = sorted(json.loads(text))
        if client:
            client.put_secret_value(SecretId=f"crs/{secret}", SecretString=text)
            written += 1
            print(f"written  crs/{secret} keys={keys}")
        else:
            print(f"dry-run  crs/{secret} keys={keys}")
    for secret, names in sorted(missing.items()):
        print(f"skipped  crs/{secret} missing variables: {', '.join(names)}")
    print(f"{'written' if client else 'would write'}: {written if client else len(payloads)}, skipped: {len(missing)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
