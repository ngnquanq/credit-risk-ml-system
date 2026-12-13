#!/usr/bin/env python3
"""Write the values of the platform Secrets that Terraform does not own into AWS Secrets Manager.

Target eks-oss's put_secrets.py, unchanged, minus the entries Terraform of this target writes itself (the SCRAM credentials of
the Kafka users, the Knative Kafka secret, the Redis auth token). Same options and behaviour: dry run unless --apply, no value is
ever printed. Production requires all active secret inputs.

  put_secrets.py --env-file ~/crs-lab.env --apply

OPS_DB_PASSWORD must be the value given to Terraform as TF_VAR_rds_master_password: it is the password of the RDS master user.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

EKS_OSS_PUT_SECRETS = Path(__file__).resolve().parent.parent / "eks-oss" / "put_secrets.py"

# Written by Terraform (modules msk and elasticache) with generated values.
TERRAFORM_OWNED = (
    "data-services/kafka-client-credentials",
    "api-gateway/kafka-client-credentials",
    "feature-registry/kafka-client-credentials",
    "kserve/knative-kafka-auth",
    "feature-registry/feast-redis-auth",
    "feature-registry/feast-redis-server-auth",  # the in-cluster Redis only; ElastiCache has the token above
)


def _load():
    spec = importlib.util.spec_from_file_location("eks_oss_put_secrets", EKS_OSS_PUT_SECRETS)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


eks_oss = _load()
SOURCES = {name: keys for name, keys in eks_oss.SOURCES.items() if name not in TERRAFORM_OWNED}


def main(argv: list[str] | None = None) -> int:
    excluded = frozenset(TERRAFORM_OWNED) | {
        "knative-eventing/knative-channel-kafka-auth",
        "kserve/model-monitoring-kafka-credentials",
    }
    return eks_oss.main(argv, excluded=excluded)


if __name__ == "__main__":
    raise SystemExit(main())
