"""Lab-only bureau provider: new identities borrow a Kaggle applicant's bureau records.

Real applicants get a fresh customer reference that the Kaggle-derived warehouse has never seen, so every lab application
is a bureau no-hit. With ``BUREAU_PROVIDER=kaggle-sim`` a configurable share of customer references is mapped, by a hash
of the reference, to one Kaggle applicant that has bureau records. The consumer then reads that applicant's records and
external scores from the warehouse and publishes them under the NEW application id, so the normal Flink and Feast path
computes real features for it. The borrowed applicant's id is replaced by the application's own id in every record, so it never reaches the topic.

The mapping is deterministic: same reference and salt, same applicant, so a replayed CDC record gives the same result.
It is for the dev environment only (ADR-0024); a real bureau has no such seam, and a production target must not set it.
"""

from __future__ import annotations

import hashlib
import os
import threading
from typing import Callable, Optional, Sequence

PROVIDER_ENV = "BUREAU_PROVIDER"
REAL = "clickhouse"
KAGGLE_SIM = "kaggle-sim"
# Selecting the simulator also needs this acknowledgement, so a copied ConfigMap cannot switch it on by accident.
DEV_ACK_ENV = "BUREAU_SIM_ENVIRONMENT"
DEV_ACK_VALUE = "dev"


def _unit(digest: bytes, start: int) -> int:
    return int.from_bytes(digest[start:start + 8], "big")


def map_reference(customer_ref: str, share: float, salt: str, applicants: Sequence[int]) -> Optional[int]:
    """The Kaggle applicant (SK_ID_CURR) this reference borrows records from, or None for a genuine no-hit.

    ``share`` of all references map; which applicant is picked is a second, independent slice of the same hash.
    """
    if not applicants or share <= 0:
        return None
    digest = hashlib.sha256(f"{salt}:{customer_ref}".encode("utf-8")).digest()
    if _unit(digest, 0) / 2**64 >= share:
        return None
    return int(applicants[_unit(digest, 8) % len(applicants)])


class KaggleSimulator:
    """``load_applicants`` returns the sorted SK_ID_CURR values that have bureau records (called once, lazily)."""

    def __init__(self, share: float, salt: str, load_applicants: Callable[[], Sequence[int]]):
        if not 0.0 <= share <= 1.0:
            raise ValueError(f"BUREAU_SIM_SHARE must be between 0 and 1, got {share}")
        self.share, self.salt = share, salt
        self._load = load_applicants
        self._applicants: Optional[Sequence[int]] = None
        self._lock = threading.Lock()

    def lookup_id(self, customer_ref: str) -> Optional[int]:
        if self.share <= 0:
            return None
        if self._applicants is None:
            with self._lock:
                if self._applicants is None:
                    self._applicants = sorted(int(v) for v in self._load())
        return map_reference(customer_ref, self.share, self.salt, self._applicants)


def provider_from_env(load_applicants: Callable[[], Sequence[int]], env=None) -> Optional[KaggleSimulator]:
    """None for the real provider (the default); a simulator for ``kaggle-sim``; anything else is an error."""
    env = os.environ if env is None else env
    name = (env.get(PROVIDER_ENV) or REAL).strip().lower()
    if name == REAL:
        return None
    if name != KAGGLE_SIM:
        raise ValueError(f"{PROVIDER_ENV} must be '{REAL}' or '{KAGGLE_SIM}', got {name!r}")
    if env.get(DEV_ACK_ENV, "").strip().lower() != DEV_ACK_VALUE:
        raise RuntimeError(f"{PROVIDER_ENV}={KAGGLE_SIM} is for the dev environment only: set {DEV_ACK_ENV}={DEV_ACK_VALUE}")
    return KaggleSimulator(float(env.get("BUREAU_SIM_SHARE", "0.5")), env.get("BUREAU_SIM_SALT", "crs-lab"), load_applicants)
