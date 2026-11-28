"""Kafka source startup mode shared by the Flink jobs."""

import os

ALLOWED_STARTUP_MODES = ("earliest-offset", "latest-offset")


def scan_startup_mode() -> str:
    # Exists so a job resubmitted without checkpoints can skip a full CDC replay (latest-offset).
    # Checkpointing plus group-offsets is Phase 2.
    mode = os.getenv("FLINK_SCAN_STARTUP_MODE") or "earliest-offset"
    if mode not in ALLOWED_STARTUP_MODES:
        raise ValueError(
            f"FLINK_SCAN_STARTUP_MODE={mode!r} is not allowed; use one of {', '.join(ALLOWED_STARTUP_MODES)}"
        )
    return mode
