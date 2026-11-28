"""Chooses the data-key wrapper from settings (APP_PII_KEY_PROVIDER=local|kms, default local)."""

from __future__ import annotations

from .crypto import PiiCipher, _unb64
from .keywrap import KmsKeyWrapper


def build_pii_cipher(settings) -> PiiCipher:
    if settings.pii_hmac_key is None:
        raise RuntimeError("APP_PII_HMAC_KEY is required (ADR-0014)")
    hmac_key = settings.pii_hmac_key.get_secret_value()
    if settings.pii_key_provider == "kms":
        if not settings.pii_kms_keys:
            raise RuntimeError("APP_PII_KMS_KEYS is required when APP_PII_KEY_PROVIDER=kms")
        return PiiCipher(KmsKeyWrapper.from_settings(settings.pii_kms_keys, settings.aws_region), _unb64(hmac_key))
    if settings.pii_keks is None:
        raise RuntimeError("APP_PII_KEKS and APP_PII_HMAC_KEY are required (ADR-0014)")
    return PiiCipher.from_settings(settings.pii_keks.get_secret_value(), hmac_key)
