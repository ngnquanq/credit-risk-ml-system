"""Fixtures for the scoring tests. The helpers live in scoring_support.py."""

import pytest
from loguru import logger

from scoring_support import Env


@pytest.fixture
def env(tmp_path) -> Env:
    return Env(tmp_path)


@pytest.fixture
def logs():
    """Captured loguru records as dicts {event, level, extra, message}."""
    records: list[dict] = []

    def sink(message):
        r = message.record
        records.append({"event": r["extra"].get("event"), "level": r["level"].name, "extra": dict(r["extra"]), "message": r["message"]})

    handler = logger.add(sink, level="DEBUG")
    yield records
    logger.remove(handler)

