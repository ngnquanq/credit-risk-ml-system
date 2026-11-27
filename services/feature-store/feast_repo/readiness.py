"""Application readiness: ready exactly once in effect, or timed out.

An application is ready when its three feature groups have landed. Callers never see keys,
TTLs or Lua. Two states keep a crash between "claim" and "publish" from losing an application:

  marker readiness:dispatched:<id>
    dispatching:<epoch>              claimed on the first 3/3, event not yet confirmed
    dispatched                       hc.feature_ready delivery confirmed
    timing_out:<epoch>:<first_seen>  hard timeout claimed, event not yet confirmed
    timed_out                        hc.feature_timeout delivery confirmed

The sweeper hands back claims stuck in an in-flight state for longer than ``redispatch_s``, so the
caller publishes again (at-least-once; the decision recorder keeps one automated decision).
Whichever of ready and timeout sets the marker first wins; the other becomes a no-op.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable

GROUPS = ("application", "external", "dwh")
_DIR = Path(__file__).resolve().parent


class ReadinessStatus(str, Enum):
    PENDING = "PENDING"
    READY_FIRST_TIME = "READY_FIRST_TIME"
    ALREADY_READY = "ALREADY_READY"


@dataclass(frozen=True)
class Incomplete:
    """Past the soft timeout: warn only."""
    sk_id_curr: str
    missing_groups: tuple[str, ...]
    first_seen_ts: float


@dataclass(frozen=True)
class TimedOut:
    sk_id_curr: str
    missing_groups: tuple[str, ...]
    first_seen_ts: float


@dataclass
class SweepResult:
    soft: list[Incomplete] = field(default_factory=list)
    timed_out: list[TimedOut] = field(default_factory=list)  # new claims and stuck claims to republish
    ready_republish: list[str] = field(default_factory=list)  # ids stuck in dispatching


class ReadinessCoordinator:
    def __init__(
        self,
        client,
        *,
        soft_timeout_s: float = 30,
        hard_timeout_s: float = 900,
        redispatch_s: float = 60,
        key_ttl_s: int = 86400,
        groups: tuple[str, ...] = GROUPS,
        clock: Callable[[], float] = time.time,
    ):
        if key_ttl_s <= hard_timeout_s + redispatch_s:
            raise ValueError("key_ttl_s must outlive the hard timeout plus the redispatch age")
        if not 0 < soft_timeout_s <= hard_timeout_s:
            raise ValueError("soft timeout must be positive and not above the hard timeout")
        self._groups = tuple(groups)
        self.soft_timeout_s, self.hard_timeout_s = soft_timeout_s, hard_timeout_s
        self.redispatch_s, self.key_ttl_s = redispatch_s, int(key_ttl_s)
        self._clock = clock
        self._arrive = client.register_script((_DIR / "readiness_arrive.lua").read_text())
        self._confirm = client.register_script((_DIR / "readiness_confirm.lua").read_text())
        self._sweep = client.register_script((_DIR / "readiness_sweep.lua").read_text())
        self._client = client

    @classmethod
    def from_env(cls, client) -> "ReadinessCoordinator":
        return cls(
            client,
            soft_timeout_s=float(os.getenv("FEAST_READINESS_SOFT_TIMEOUT_S", 30)),
            hard_timeout_s=float(os.getenv("FEAST_READINESS_TIMEOUT_S", 900)),
            redispatch_s=float(os.getenv("FEAST_READINESS_REDISPATCH_S", 60)),
            key_ttl_s=int(os.getenv("FEAST_READINESS_KEY_TTL_S", 86400)),
        )

    # Key names live here only.
    @staticmethod
    def _groups_key(sk: str) -> str:
        return f"readiness:groups:{sk}"

    @staticmethod
    def _marker(sk: str) -> str:
        return f"readiness:dispatched:{sk}"

    _PENDING, _WATCH, _INFLIGHT = "readiness:pending", "readiness:watch", "readiness:inflight"

    def register_arrival(self, sk_id_curr: str, group: str) -> ReadinessStatus:
        if group not in self._groups:
            raise ValueError(f"Unknown feature group {group!r}")
        sk = str(sk_id_curr)
        code = self._arrive(
            keys=[self._groups_key(sk), self._PENDING, self._WATCH, self._marker(sk), self._INFLIGHT],
            args=[group, repr(float(self._clock())), self.key_ttl_s, sk, len(self._groups)],
        )
        return {0: ReadinessStatus.PENDING, 1: ReadinessStatus.READY_FIRST_TIME,
                2: ReadinessStatus.ALREADY_READY}[int(code)]

    def confirm_ready(self, sk_id_curr: str) -> None:
        self._confirm_marker(str(sk_id_curr), "dispatched")

    def confirm_timeout(self, sk_id_curr: str) -> None:
        self._confirm_marker(str(sk_id_curr), "timed_out")

    def _confirm_marker(self, sk: str, final: str) -> None:
        self._confirm(keys=[self._marker(sk), self._INFLIGHT], args=[final, self.key_ttl_s, sk])

    def sweep(self, limit: int = 500) -> SweepResult:
        raw = self._sweep(
            keys=[self._PENDING, self._WATCH, self._INFLIGHT],
            args=[int(self._clock()), self.soft_timeout_s, self.hard_timeout_s, self.redispatch_s,
                  self.key_ttl_s, limit, "readiness:groups:", "readiness:dispatched:", ",".join(self._groups)],
        )
        result = SweepResult()
        for kind, sk, first, missing in raw:
            kind, sk, first, missing = (_text(x) for x in (kind, sk, first, missing))
            miss = tuple(m for m in missing.split(",") if m)
            if kind == "soft":
                result.soft.append(Incomplete(sk, miss, float(first)))
            elif kind == "timeout":
                result.timed_out.append(TimedOut(sk, miss, float(first)))
            else:
                result.ready_republish.append(sk)
        return result

    def pending_size(self) -> int:
        return int(self._client.zcard(self._PENDING))


def _text(value) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)
