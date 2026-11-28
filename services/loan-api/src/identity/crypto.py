"""Envelope encryption and keyed hashing for applicant personal data (ADR-0014).

- Each value is encrypted with its own random 256-bit data key (AES-256-GCM); the data key is
  wrapped with the active key-encryption key (KEK). The field name is authenticated data, so a
  ciphertext cannot be moved to another column unnoticed.
- KEKs form a keyring ``{key_id: key}``; the first is active, older ones only decrypt (rotation).
- Exact-match lookup of the citizen ID uses HMAC-SHA256 with a separate key, never a plain hash.
  The HMAC keys also form a keyring (``h2:<b64>,h1:<b64>``): the first computes new values, which are
  stored as ``<id>:<hex>``; the id ``h1`` is the unversioned legacy form (bare hex), so values written
  before versioning keep working. Lookups try every key until ``scripts/ops/rewrap_pii.py --recompute-hmac``
  has moved all rows to the active one.
- Plain values never leave this module except through ``decrypt``; callers log and audit masks only.

The wrapping step is a ``KeyWrapper`` (``LocalKeyring`` here, ``KmsKeyWrapper`` in ``keywrap.py``).

Token format (ASCII): ``v1.<key_id>.<wrap_nonce>.<wrapped_dek>.<nonce>.<ciphertext>``, base64url parts.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import threading
from collections.abc import Mapping
from typing import NamedTuple, Protocol

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from loguru import logger as _log

_VERSION = "v1"
LEGACY_HMAC_ID = "h1"  # unversioned values (bare hex digest) were made by this key


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def parse_keyring(spec: str) -> dict[str, bytes]:
    """'k2:<base64 32 bytes>,k1:<...>' -> ordered keyring; the first key is active."""
    keyring: dict[str, bytes] = {}
    for part in filter(None, (p.strip() for p in spec.split(","))):
        key_id, _, encoded = part.partition(":")
        key = _unb64(encoded)
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,16}", key_id) or len(key) != 32:
            raise ValueError("Each KEK must be '<id>:<base64 of 32 bytes>'")
        keyring[key_id] = key
    if not keyring:
        raise ValueError("At least one KEK is required")
    return keyring


def parse_hmac_keyring(spec: str) -> dict[str, bytes]:
    """'h2:<b64>,h1:<b64>' -> ordered keyring (first computes). A bare base64 key is the legacy ``h1``."""
    spec = (spec or "").strip()
    if ":" not in spec:
        keyring = {LEGACY_HMAC_ID: _unb64(spec)} if spec else {}
    else:
        keyring = {}
        for part in filter(None, (p.strip() for p in spec.split(","))):
            key_id, _, encoded = part.partition(":")
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,16}", key_id) or key_id in keyring:
                raise ValueError("Each HMAC key must be '<unique id>:<base64>'")
            keyring[key_id] = _unb64(encoded)
    if not keyring:
        raise ValueError("At least one HMAC key is required")
    if any(len(k) < 32 for k in keyring.values()):
        raise ValueError("HMAC key must be at least 32 bytes")
    return keyring


class WrapCounter:
    """Wraps per KEK id in this process. NIST SP 800-38D caps random-nonce AES-GCM at 2^32 uses per key.

    In memory only (no database write per call); ``snapshot()`` feeds a metric or a log line. A line is
    logged every ``log_every`` wraps and a warning from ``warn_at`` (2^28, 1/16 of the limit) onwards.
    The count restarts with the process: sum across pods and restarts in the log or metric backend.
    """

    def __init__(self, log_every: int = 1_000_000, warn_at: int = 2**28):
        self._counts: dict[str, int] = {}
        self._lock = threading.Lock()
        self._log_every, self._warn_at = log_every, warn_at

    def add(self, key_id: str) -> None:
        with self._lock:
            n = self._counts[key_id] = self._counts.get(key_id, 0) + 1
        if n >= self._warn_at and n % self._log_every == 0:
            _log.warning("kek_wrap_count_high key_id={} wraps={} limit={}", key_id, n, 2**32)
        elif n % self._log_every == 0:
            _log.info("kek_wrap_count key_id={} wraps={}", key_id, n)

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counts)


WRAP_COUNTER = WrapCounter()


def normalize_citizen_id(value: str) -> str:
    digits = re.sub(r"\D", "", value or "")
    if len(digits) != 12:
        raise ValueError("Citizen ID must have 12 digits")
    return digits


def normalize_phone(value: str) -> str:
    digits = re.sub(r"\D", "", value or "")
    if digits.startswith("84") and len(digits) == 11:
        digits = "0" + digits[2:]
    if not re.fullmatch(r"0\d{9}", digits):
        raise ValueError("Phone must be a 10-digit Vietnamese number")
    return digits


def mask_citizen_id(last3: str) -> str:
    return f"••• ••• ••• {last3}"


def mask_phone(last3: str) -> str:
    return f"•••• ••• {last3}"


class WrappedKey(NamedTuple):
    key_id: str
    nonce: bytes  # wrap nonce for LocalKeyring; empty for KMS
    blob: bytes


class KeyWrapper(Protocol):
    remote: bool  # True when wrap/unwrap perform network calls (callers keep them off the event loop)

    @property
    def active_key_id(self) -> str: ...

    def key_ids(self) -> frozenset[str]: ...

    def knows(self, key_id: str) -> bool: ...

    def wrap(self, field: str, dek: bytes) -> WrappedKey: ...

    def unwrap(self, field: str, key_id: str, nonce: bytes, blob: bytes) -> bytes:
        """Raises ValueError for an unknown ``key_id``."""
        ...


class LocalKeyring:
    remote = False

    def __init__(self, keyring: Mapping[str, bytes]):
        if not keyring:
            raise ValueError("At least one KEK is required")
        self._keyring = dict(keyring)
        self._active = next(iter(self._keyring))

    @property
    def active_key_id(self) -> str:
        return self._active

    def key_ids(self) -> frozenset[str]:
        return frozenset(self._keyring)

    def knows(self, key_id: str) -> bool:
        return key_id in self._keyring

    def wrap(self, field: str, dek: bytes) -> WrappedKey:
        nonce = os.urandom(12)
        blob = AESGCM(self._keyring[self._active]).encrypt(nonce, dek, self._active.encode())
        return WrappedKey(self._active, nonce, blob)

    def unwrap(self, field: str, key_id: str, nonce: bytes, blob: bytes) -> bytes:
        if key_id not in self._keyring:
            raise ValueError("Unknown token version or key")
        return AESGCM(self._keyring[key_id]).decrypt(nonce, blob, key_id.encode())


class PiiCipher:
    def __init__(self, wrapper: KeyWrapper | Mapping[str, bytes], hmac_key: bytes | Mapping[str, bytes],
                 counter: WrapCounter | None = None):
        """``wrapper`` protects the data keys; a plain ``{key_id: key}`` mapping means ``LocalKeyring``.

        ``hmac_key`` is one key (the legacy ``h1``) or an ordered ``{hmac_id: key}`` keyring (first computes).
        """
        if isinstance(wrapper, Mapping):
            wrapper = LocalKeyring(wrapper)
        ring = dict(hmac_key) if isinstance(hmac_key, Mapping) else {LEGACY_HMAC_ID: hmac_key}
        if not ring or any(len(k) < 32 for k in ring.values()):
            raise ValueError("HMAC key must be at least 32 bytes")
        self._wrapper = wrapper
        self._hmac_keys = ring
        self._hmac_active = next(iter(ring))
        self._counter = counter or WRAP_COUNTER

    @classmethod
    def from_settings(cls, keks: str, hmac_key_b64: str) -> PiiCipher:
        return cls(LocalKeyring(parse_keyring(keks)), parse_hmac_keyring(hmac_key_b64))

    @property
    def active_key_id(self) -> str:
        return self._wrapper.active_key_id

    @property
    def active_hmac_id(self) -> str:
        return self._hmac_active

    def wrapper_key_ids(self) -> frozenset[str]:
        """Every KEK id this cipher can read (active and legacy)."""
        return self._wrapper.key_ids()

    def hmac_ids(self) -> list[str]:
        return list(self._hmac_keys)

    @property
    def is_remote(self) -> bool:
        """True when encrypt/decrypt call out to a key service and must not run on the event loop."""
        return self._wrapper.remote

    def encrypt(self, field: str, plaintext: str) -> str:
        dek = AESGCM.generate_key(bit_length=256)
        nonce = os.urandom(12)
        ciphertext = AESGCM(dek).encrypt(nonce, plaintext.encode(), field.encode())
        return self._seal(field, dek, nonce, ciphertext)

    def _seal(self, field: str, dek: bytes, nonce: bytes, ciphertext: bytes) -> str:
        wrapped = self._wrapper.wrap(field, dek)
        self._counter.add(wrapped.key_id)
        return ".".join(
            [_VERSION, wrapped.key_id, _b64(wrapped.nonce), _b64(wrapped.blob), _b64(nonce), _b64(ciphertext)]
        )

    def _open_dek(self, field: str, token: str) -> tuple[bytes, bytes, bytes]:
        version, key_id, wrap_nonce, wrapped, nonce, ciphertext = token.split(".")
        if version != _VERSION or not self._wrapper.knows(key_id):
            raise ValueError("Unknown token version or key")
        dek = self._wrapper.unwrap(field, key_id, _unb64(wrap_nonce), _unb64(wrapped))
        return dek, _unb64(nonce), _unb64(ciphertext)

    def decrypt(self, field: str, token: str) -> str:
        dek, nonce, ciphertext = self._open_dek(field, token)
        return AESGCM(dek).decrypt(nonce, ciphertext, field.encode()).decode()

    def needs_rotation(self, token: str) -> bool:
        return token_key_id(token) != self.active_key_id

    def rewrap(self, field: str, token: str, verify: bool = True) -> str:
        """Same data key and ciphertext, data key wrapped by the active KEK. The value is never decrypted."""
        dek, nonce, ciphertext = self._open_dek(field, token)
        new = self._seal(field, dek, nonce, ciphertext)
        if verify:
            _, key_id, wrap_nonce, wrapped, *_ = new.split(".")
            if self._wrapper.unwrap(field, key_id, _unb64(wrap_nonce), _unb64(wrapped)) != dek:
                raise RuntimeError("Re-wrapped data key does not match; token left unchanged")
        return new

    def _digest(self, key_id: str, message: str) -> str:
        hexd = hmac.new(self._hmac_keys[key_id], message.encode(), hashlib.sha256).hexdigest()
        return hexd if key_id == LEGACY_HMAC_ID else f"{key_id}:{hexd}"

    def citizen_id_hmac(self, citizen_id: str) -> str:
        """Blind index under the active HMAC key (``<id>:<hex>``; bare hex when the active key is ``h1``)."""
        return self._digest(self._hmac_active, normalize_citizen_id(citizen_id))

    def citizen_id_hmacs(self, citizen_id: str) -> list[str]:
        """Blind index under every key, active first: what a lookup must try while rows are migrating."""
        normalized = normalize_citizen_id(citizen_id)
        return [self._digest(k, normalized) for k in self._hmac_keys]

    def hmac_id_of(self, digest: str) -> str:
        """HMAC key id a stored digest was made with (bare hex = legacy ``h1``)."""
        key_id, sep, _ = digest.partition(":")
        return key_id if sep else LEGACY_HMAC_ID

    def owner_tag(self, subject: str) -> str:
        """Stable, non-reversible prefix for a user's uploads (no subject id in object keys).

        Uses the OLDEST HMAC key: the tag is part of stored object keys, so it must not change when a
        newer blind-index key is added. Retiring the oldest key needs the objects to be re-keyed first.
        """
        key = self._hmac_keys[next(reversed(self._hmac_keys))]
        return hmac.new(key, f"owner:{subject}".encode(), hashlib.sha256).hexdigest()[:24]


def token_key_id(token: str) -> str:
    """KEK id inside a token, without decrypting anything."""
    return token.split(".", 2)[1]
