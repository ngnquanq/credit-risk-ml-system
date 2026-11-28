"""Data-key wrapping for applicant personal data (ADR-0014).

``PiiCipher`` encrypts each value with its own data key (DEK). A ``KeyWrapper`` protects that DEK:

- ``LocalKeyring`` (in ``crypto.py``, so that module stays self-contained): AES-GCM under key-encryption keys held in settings (today's behaviour, token
  format unchanged).
- ``KmsKeyWrapper``: AWS KMS ``Encrypt``/``Decrypt`` of the DEK. The encryption context names the
  field, so a wrapped key cannot be replayed for another column.

The ``key_id`` stored per row is a short alias (``VARCHAR(16)``), never a KMS key id or ARN; the
alias maps to a KMS key in configuration, so rebuilding a key or switching region does not touch rows.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .crypto import KeyWrapper, LocalKeyring, WrappedKey

__all__ = ["CompositeKeyWrapper", "KeyWrapper", "KmsKeyWrapper", "LocalKeyring", "WrappedKey", "parse_kms_keys"]

_ALIAS = re.compile(r"[A-Za-z0-9_-]{1,16}")


def parse_kms_keys(spec: str) -> dict[str, str]:
    """'kms2:alias/pii-v2,kms1:<key id or ARN>' -> ordered alias map; the first alias is active."""
    keys: dict[str, str] = {}
    for part in filter(None, (p.strip() for p in spec.split(","))):
        alias, _, kms_key = part.partition(":")
        if not _ALIAS.fullmatch(alias) or not kms_key:
            raise ValueError("Each KMS key must be '<alias up to 16 chars>:<KMS key id, ARN or alias/name>'")
        keys[alias] = kms_key
    if not keys:
        raise ValueError("At least one KMS key is required")
    return keys


class KmsKeyWrapper:
    remote = True

    def __init__(self, client: Any, keys: Mapping[str, str]):
        """``client`` is a boto3 KMS client (anything with ``encrypt`` and ``decrypt``)."""
        if not keys:
            raise ValueError("At least one KMS key is required")
        self._client = client
        self._keys = dict(keys)
        self._active = next(iter(self._keys))

    @classmethod
    def from_settings(cls, spec: str, region: str, client: Any = None) -> KmsKeyWrapper:
        if client is None:
            import boto3  # lazy: only the KMS provider needs it
            from botocore.config import Config

            # Endpoint (AWS_ENDPOINT_URL) and CA (AWS_CA_BUNDLE) come from the environment; unset = real AWS.
            client = boto3.client(
                "kms", region_name=region, config=Config(connect_timeout=3, read_timeout=10, retries={"max_attempts": 3})
            )
        return cls(client, parse_kms_keys(spec))

    @property
    def active_key_id(self) -> str:
        return self._active

    def key_ids(self) -> frozenset[str]:
        return frozenset(self._keys)

    def knows(self, key_id: str) -> bool:
        return key_id in self._keys

    def wrap(self, field: str, dek: bytes) -> WrappedKey:
        out = self._client.encrypt(
            KeyId=self._keys[self._active], Plaintext=dek, EncryptionContext={"field": field}
        )
        return WrappedKey(self._active, b"", out["CiphertextBlob"])

    def unwrap(self, field: str, key_id: str, nonce: bytes, blob: bytes) -> bytes:
        if key_id not in self._keys:
            raise ValueError("Unknown token version or key")
        out = self._client.decrypt(
            KeyId=self._keys[key_id], CiphertextBlob=blob, EncryptionContext={"field": field}
        )
        return out["Plaintext"]


class CompositeKeyWrapper:
    """Wraps with the ``primary`` provider; unwraps by key id from the primary or the ``legacy`` one.

    Moving from local KEKs to KMS (or back) leaves rows wrapped by the old provider. Reading them needs
    the old keys for as long as any token carries their id; ``scripts/ops/rewrap_pii.py`` moves them to
    the active key and reports when none is left. Key ids are what routes a token, so they must be unique
    across both providers; a clash is refused at start-up instead of failing on some later read.
    """

    def __init__(self, primary: KeyWrapper, legacy: KeyWrapper):
        clash = primary.key_ids() & legacy.key_ids()
        if clash:
            raise ValueError(f"Key ids must be unique across providers; used twice: {', '.join(sorted(clash))}")
        self._primary, self._legacy = primary, legacy
        self.remote = primary.remote or legacy.remote

    @property
    def active_key_id(self) -> str:
        return self._primary.active_key_id

    def key_ids(self) -> frozenset[str]:
        return self._primary.key_ids() | self._legacy.key_ids()

    def knows(self, key_id: str) -> bool:
        return self._primary.knows(key_id) or self._legacy.knows(key_id)

    def wrap(self, field: str, dek: bytes) -> WrappedKey:
        return self._primary.wrap(field, dek)

    def unwrap(self, field: str, key_id: str, nonce: bytes, blob: bytes) -> bytes:
        provider = self._primary if self._primary.knows(key_id) else self._legacy
        return provider.unwrap(field, key_id, nonce, blob)
