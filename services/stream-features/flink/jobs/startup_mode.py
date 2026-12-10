"""Kafka source startup mode shared by the Flink jobs."""

import os

ALLOWED_STARTUP_MODES = ("earliest-offset", "latest-offset", "group-offsets")


def scan_startup_mode() -> str:
    # Exists so a job resubmitted without checkpoints can skip a full CDC replay (latest-offset).
    # group-offsets (target eks-oss, with checkpoints in in-cluster MinIO) resumes from the consumer group's committed offsets.
    mode = os.getenv("FLINK_SCAN_STARTUP_MODE") or "earliest-offset"
    if mode not in ALLOWED_STARTUP_MODES:
        raise ValueError(
            f"FLINK_SCAN_STARTUP_MODE={mode!r} is not allowed; use one of {', '.join(ALLOWED_STARTUP_MODES)}"
        )
    return mode


def offset_reset_option() -> str:
    """Extra source option for group-offsets: a group with no committed offset starts from the earliest record."""
    if scan_startup_mode() != "group-offsets":
        return ""
    return "            'properties.auto.offset.reset' = 'earliest',\n"
