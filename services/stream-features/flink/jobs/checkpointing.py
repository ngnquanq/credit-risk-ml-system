"""Durable checkpoints for the Flink jobs, switched on by environment (ADR-0007, runbook docs/runbooks/flink-restore.md).

``FLINK_CHECKPOINT_DIR`` unset (the lab as it runs today): nothing is set and the job behaves as before.
Set (for example ``s3://flink-state/checkpoints``): each job checkpoints to ``<dir>/<job name>/<job id>/chk-N``,
exactly-once mode, retained when the job is cancelled, so a resubmit can start from the newest one with ``flink run -s``.

The Kafka sinks of both jobs are ``upsert-kafka``: they write by key, so a replay after a restore overwrites the same keys
(effectively once); the connector has no transactional mode. Exactly-once therefore holds for the state and the source offsets.
"""

import os
from typing import Mapping, Optional

DEFAULT_INTERVAL = "60s"
DEFAULT_TIMEOUT = "10min"


def checkpoint_options(job_name: str, env: Optional[Mapping[str, str]] = None) -> dict:
    """The Flink options for one job; empty when checkpointing is not configured."""
    env = os.environ if env is None else env
    base = (env.get("FLINK_CHECKPOINT_DIR") or "").rstrip("/")
    if not base:
        return {}
    if "/" in job_name or not job_name:
        raise ValueError(f"job name {job_name!r} cannot be a path segment")
    return {
        "execution.checkpointing.interval": env.get("FLINK_CHECKPOINT_INTERVAL") or DEFAULT_INTERVAL,
        "execution.checkpointing.mode": "EXACTLY_ONCE",
        "execution.checkpointing.timeout": env.get("FLINK_CHECKPOINT_TIMEOUT") or DEFAULT_TIMEOUT,
        "execution.checkpointing.min-pause": "10s",
        "execution.checkpointing.tolerable-failed-checkpoints": "3",
        "execution.checkpointing.externalized-checkpoint-retention": "RETAIN_ON_CANCELLATION",
        "state.checkpoints.dir": f"{base}/{job_name}",
        "state.checkpoints.num-retained": "3",
    }


def apply_checkpointing(t_env, job_name: str, env: Optional[Mapping[str, str]] = None) -> dict:
    """Set the options on a TableEnvironment's configuration; returns what was set."""
    options = checkpoint_options(job_name, env)
    if options:
        config = t_env.get_config().get_configuration()
        for key, value in options.items():
            config.set_string(key, value)
    return options
