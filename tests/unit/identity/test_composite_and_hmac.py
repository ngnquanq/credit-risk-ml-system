"""Mixed keyrings (local + KMS), HMAC blind-index versions and the wrap counter."""

import base64
import os

import pytest
from identity import CompositeKeyWrapper, KmsKeyWrapper, LocalKeyring, PiiCipher, build_pii_cipher
from identity.crypto import WrapCounter, parse_hmac_keyring, token_key_id
from pydantic import SecretStr

from tests.unit.identity.test_keywrap_contract import FakeKms


def _key() -> bytes:
    return os.urandom(32)


def _b64(k: bytes) -> str:
    return base64.urlsafe_b64encode(k).decode()


def test_composite_reads_both_and_writes_with_primary():
    kms = FakeKms()
    local = LocalKeyring({"k1": _key()})
    old = PiiCipher(local, _key())
    legacy_token = old.encrypt("phone", "0912345678")
    mixed = PiiCipher(CompositeKeyWrapper(KmsKeyWrapper(kms, {"kms1": "alias/a"}), local), _key())
    assert mixed.active_key_id == "kms1" and mixed.is_remote
    assert mixed.decrypt("phone", legacy_token) == "0912345678"  # local k1 token, KMS active
    new_token = mixed.encrypt("phone", "0987654321")
    assert token_key_id(new_token) == "kms1" and mixed.decrypt("phone", new_token) == "0987654321"
    assert mixed.needs_rotation(legacy_token) and not mixed.needs_rotation(new_token)


def test_composite_refuses_clashing_ids_at_startup():
    with pytest.raises(ValueError, match="k1"):
        CompositeKeyWrapper(KmsKeyWrapper(FakeKms(), {"k1": "alias/a"}), LocalKeyring({"k1": _key()}))


def test_unknown_id_is_still_refused():
    mixed = CompositeKeyWrapper(KmsKeyWrapper(FakeKms(), {"kms1": "alias/a"}), LocalKeyring({"k1": _key()}))
    assert not mixed.knows("zz") and mixed.key_ids() == {"kms1", "k1"}


class _S:
    def __init__(self, **kw):
        self.pii_key_provider, self.pii_kms_keys, self.pii_keks, self.pii_legacy_keks = "local", None, None, None
        self.pii_hmac_key, self.aws_region = SecretStr(_b64(_key())), "us-east-1"
        self.__dict__.update(kw)


def test_factory_kms_reuses_keks_as_legacy(monkeypatch):
    kms = FakeKms()
    monkeypatch.setattr(KmsKeyWrapper, "from_settings",
                        classmethod(lambda cls, spec, region, client=None: cls(kms, {"kms1": "alias/x"})))
    keks = f"k1:{_b64(_key())}"
    old_token = build_pii_cipher(_S(pii_keks=SecretStr(keks))).encrypt("phone", "0912345678")
    mixed = build_pii_cipher(_S(pii_key_provider="kms", pii_kms_keys="kms1:alias/x", pii_keks=SecretStr(keks)))
    assert mixed.active_key_id == "kms1" and mixed.decrypt("phone", old_token) == "0912345678"
    # APP_PII_LEGACY_KEKS wins over APP_PII_KEKS
    only_legacy = build_pii_cipher(_S(pii_key_provider="kms", pii_kms_keys="kms1:alias/x",
                                      pii_legacy_keks=SecretStr(keks)))
    assert only_legacy.decrypt("phone", old_token) == "0912345678"


def test_factory_fails_fast_on_id_clash(monkeypatch):
    monkeypatch.setattr(KmsKeyWrapper, "from_settings",
                        classmethod(lambda cls, spec, region, client=None: cls(FakeKms(), {"k1": "alias/x"})))
    with pytest.raises(ValueError):
        build_pii_cipher(_S(pii_key_provider="kms", pii_kms_keys="k1:alias/x", pii_keks=SecretStr(f"k1:{_b64(_key())}")))


def test_rewrap_keeps_data_and_moves_the_key():
    old_wrapper = LocalKeyring({"k1": _key()})
    token = PiiCipher(old_wrapper, _key()).encrypt("citizen_id", "001091234789")
    new = PiiCipher(CompositeKeyWrapper(KmsKeyWrapper(FakeKms(), {"kms1": "alias/a"}), old_wrapper), _key())
    moved = new.rewrap("citizen_id", token)
    assert token_key_id(moved) == "kms1" and new.decrypt("citizen_id", moved) == "001091234789"
    assert moved.split(".")[4:] == token.split(".")[4:]  # data nonce and ciphertext untouched


# --- HMAC blind index ---------------------------------------------------------------------------------

def test_single_key_keeps_the_unversioned_digest():
    key = _key()
    plain = PiiCipher({"k1": _key()}, key)
    ring = PiiCipher({"k1": _key()}, parse_hmac_keyring(_b64(key)))
    digest = plain.citizen_id_hmac("001091234789")
    assert len(digest) == 64 and ":" not in digest
    assert digest == ring.citizen_id_hmac("001091234789")
    assert plain.active_hmac_id == "h1"


def test_versioned_digest_and_lookup_tries_every_key():
    k1, k2 = _key(), _key()
    before = PiiCipher({"k1": _key()}, parse_hmac_keyring(_b64(k1)))
    after = PiiCipher({"k1": _key()}, parse_hmac_keyring(f"h2:{_b64(k2)},h1:{_b64(k1)}"))
    old_digest = before.citizen_id_hmac("001091234789")
    new_digest = after.citizen_id_hmac("001091234789")
    assert new_digest.startswith("h2:") and len(new_digest) == 67
    assert after.citizen_id_hmacs("0010 9123 4789") == [new_digest, old_digest]  # active first, old still found
    assert after.hmac_id_of(old_digest) == "h1" and after.hmac_id_of(new_digest) == "h2"


def test_owner_tag_does_not_change_when_a_new_hmac_key_is_added():
    k1 = _key()
    tag = PiiCipher({"k1": _key()}, k1).owner_tag("user-1")
    rotated = PiiCipher({"k1": _key()}, parse_hmac_keyring(f"h2:{_b64(_key())},h1:{_b64(k1)}"))
    assert rotated.owner_tag("user-1") == tag


def test_hmac_keyring_validation():
    for bad in ("h2:" + _b64(os.urandom(8)), f"h2:{_b64(_key())},h2:{_b64(_key())}", ""):
        with pytest.raises(ValueError):
            parse_hmac_keyring(bad)


# --- wrap counter -------------------------------------------------------------------------------------

def test_wrap_counter_counts_per_kek_without_io():
    from loguru import logger

    lines: list[str] = []
    sink = logger.add(lambda m: lines.append(str(m)), level="INFO")
    try:
        counter = WrapCounter(log_every=2, warn_at=3)
        cipher = PiiCipher({"k2": _key(), "k1": _key()}, _key(), counter=counter)
        for _ in range(4):
            cipher.encrypt("phone", "0912345678")
    finally:
        logger.remove(sink)
    assert counter.snapshot() == {"k2": 4}
    assert any("kek_wrap_count_high key_id=k2 wraps=4" in line for line in lines)
    assert not any("0912345678" in line for line in lines)
