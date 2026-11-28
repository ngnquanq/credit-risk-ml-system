"""Provider selection from settings and the async boundary of the identity repository."""

import asyncio
import base64
import os
import threading

import pytest
from identity import KmsKeyWrapper, build_pii_cipher
from identity.repository import IdentityRepository
from pydantic import SecretStr


def _b64() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


class _S:
    def __init__(self, **kw):
        self.pii_key_provider, self.pii_kms_keys, self.pii_keks = "local", None, None
        self.pii_hmac_key, self.aws_region = SecretStr(_b64()), "us-east-1"
        self.__dict__.update(kw)


def test_default_provider_is_local():
    cipher = build_pii_cipher(_S(pii_keks=SecretStr(f"k1:{_b64()}")))
    assert not cipher.is_remote and cipher.active_key_id == "k1"


def test_local_requires_keks_and_hmac():
    with pytest.raises(RuntimeError):
        build_pii_cipher(_S())
    with pytest.raises(RuntimeError):
        build_pii_cipher(_S(pii_hmac_key=None, pii_keks=SecretStr(f"k1:{_b64()}")))


def test_kms_provider_uses_alias_and_requires_keys(monkeypatch):
    monkeypatch.setattr(KmsKeyWrapper, "from_settings", classmethod(lambda cls, spec, region, client=None: cls(object(), {"kms1": "alias/x"})))
    cipher = build_pii_cipher(_S(pii_key_provider="kms", pii_kms_keys="kms1:alias/x"))
    assert cipher.is_remote and cipher.active_key_id == "kms1"
    with pytest.raises(RuntimeError):
        build_pii_cipher(_S(pii_key_provider="kms"))


class _SlowCipher:
    """Remote-looking cipher that records which thread did the work."""

    is_remote = True
    active_key_id = "kms1"

    def __init__(self):
        self.threads = []

    def encrypt(self, field, value):
        self.threads.append(threading.current_thread())
        return f"enc:{field}"

    decrypt = encrypt


def test_remote_cipher_calls_leave_the_event_loop_thread():
    cipher = _SlowCipher()
    repo = IdentityRepository(db=None, cipher=cipher)  # type: ignore[arg-type]

    async def run():
        main = threading.current_thread()
        await repo._crypt(cipher.encrypt, "phone", "0912345678")
        return main

    main = asyncio.run(run())
    assert cipher.threads and cipher.threads[0] is not main


def test_local_cipher_calls_stay_inline():
    class Local(_SlowCipher):
        is_remote = False

    cipher = Local()
    repo = IdentityRepository(db=None, cipher=cipher)  # type: ignore[arg-type]

    async def run():
        await repo._crypt(cipher.encrypt, "phone", "x")
        return threading.current_thread()

    loop_thread = asyncio.run(run())
    assert cipher.threads[0] is loop_thread
