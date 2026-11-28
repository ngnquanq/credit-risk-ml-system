"""Chooses the data-key wrapper from settings.

APP_PII_KEY_PROVIDER=local|kms (default local) picks the provider that wraps NEW data keys. Tokens made by
the other provider stay readable: with ``kms``, the local keyring is added for reading from
APP_PII_LEGACY_KEKS (or APP_PII_KEKS when that is unset); the old ids must not clash with the KMS aliases.
"""

from __future__ import annotations

from .crypto import LocalKeyring, PiiCipher, parse_hmac_keyring, parse_keyring
from .keywrap import CompositeKeyWrapper, KmsKeyWrapper


def _secret(value) -> str | None:
    return value.get_secret_value() if value is not None else None


def build_pii_cipher(settings) -> PiiCipher:
    if settings.pii_hmac_key is None:
        raise RuntimeError("APP_PII_HMAC_KEY is required (ADR-0014)")
    hmac_keys = parse_hmac_keyring(settings.pii_hmac_key.get_secret_value())
    if settings.pii_key_provider == "kms":
        if not settings.pii_kms_keys:
            raise RuntimeError("APP_PII_KMS_KEYS is required when APP_PII_KEY_PROVIDER=kms")
        wrapper = KmsKeyWrapper.from_settings(settings.pii_kms_keys, settings.aws_region)
        legacy = _secret(getattr(settings, "pii_legacy_keks", None)) or _secret(settings.pii_keks)
        if legacy:
            wrapper = CompositeKeyWrapper(wrapper, LocalKeyring(parse_keyring(legacy)))
        return PiiCipher(wrapper, hmac_keys)
    if settings.pii_keks is None:
        raise RuntimeError("APP_PII_KEKS and APP_PII_HMAC_KEY are required (ADR-0014)")
    return PiiCipher(LocalKeyring(parse_keyring(settings.pii_keks.get_secret_value())), hmac_keys)
