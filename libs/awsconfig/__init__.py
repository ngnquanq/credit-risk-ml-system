"""One place that builds boto3 S3 clients, so every service signs and addresses requests the same way.

- ``s3v4`` signatures: presigned URLs signed with the default scheme are rejected by S3-compatible
  servers and by some regions.
- Path-style addressing: works with MinIO, the AWS emulator and real S3 (buckets here have no dots issue).
- Region comes from the caller or ``AWS_DEFAULT_REGION`` / ``AWS_REGION``, default ``us-east-1``.
- Endpoint: a value, else ``AWS_ENDPOINT_URL`` (read by boto3), else real AWS.
- CA bundle: ``AWS_CA_BUNDLE`` is read by boto3 itself; nothing to pass.
- Credentials: explicit keys when given (MinIO users), else the default chain (IRSA, instance role).
"""

from __future__ import annotations

import os
from typing import Any, Optional

DEFAULT_REGION = "us-east-1"


def resolve_region(region: Optional[str] = None) -> str:
    return region or os.getenv("AWS_DEFAULT_REGION") or os.getenv("AWS_REGION") or DEFAULT_REGION


def s3_config(*, connect_timeout: Optional[float] = None, read_timeout: Optional[float] = None, max_attempts: int = 3):
    from botocore.config import Config

    options: dict[str, Any] = {
        "signature_version": "s3v4",
        "s3": {"addressing_style": "path"},
        "retries": {"max_attempts": max_attempts},
    }
    if connect_timeout is not None:
        options["connect_timeout"] = connect_timeout
    if read_timeout is not None:
        options["read_timeout"] = read_timeout
    return Config(**options)


def s3_client(
    *,
    endpoint_url: Optional[str] = None,
    region: Optional[str] = None,
    access_key_id: Optional[str] = None,
    secret_access_key: Optional[str] = None,
    connect_timeout: Optional[float] = None,
    read_timeout: Optional[float] = None,
    max_attempts: int = 3,
):
    import boto3  # imported here: callers that never touch S3 do not need it

    return boto3.client(
        "s3",
        endpoint_url=endpoint_url or None,
        region_name=resolve_region(region),
        aws_access_key_id=access_key_id or None,
        aws_secret_access_key=secret_access_key or None,
        config=s3_config(connect_timeout=connect_timeout, read_timeout=read_timeout, max_attempts=max_attempts),
    )
