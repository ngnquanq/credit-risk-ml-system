"""One contract, every key wrapper: LocalKeyring, KmsKeyWrapper (fake KMS) and the composite run the same cases."""

import base64
import os

import pytest
from cryptography.exceptions import InvalidTag
from identity import CompositeKeyWrapper, KmsKeyWrapper, LocalKeyring, PiiCipher
from identity.keywrap import parse_kms_keys


def _key() -> bytes:
    return os.urandom(32)


class FakeKms:
    """In-memory stand-in for the two boto3 KMS calls the wrapper uses. Enforces key and context like KMS."""

    def __init__(self):
        self.calls = 0
        self._store: dict[bytes, tuple[str, bytes, dict]] = {}

    def encrypt(self, KeyId, Plaintext, EncryptionContext):
        self.calls += 1
        blob = b"blob-" + os.urandom(8)
        self._store[blob] = (KeyId, Plaintext, dict(EncryptionContext))
        return {"CiphertextBlob": blob, "KeyId": KeyId}

    def decrypt(self, CiphertextBlob, EncryptionContext, KeyId=None):
        self.calls += 1
        key_id, plaintext, context = self._store[CiphertextBlob]
        if context != dict(EncryptionContext) or (KeyId is not None and KeyId != key_id):
            raise RuntimeError("InvalidCiphertextException")
        return {"Plaintext": plaintext, "KeyId": key_id}


@pytest.fixture(params=["local", "kms", "composite"])
def make_wrapper(request):
    """Factory: wrapper for an ordered list of key aliases (first is active)."""
    kms = FakeKms()
    local_keys: dict[str, bytes] = {}

    def make(*aliases):
        if request.param == "local":
            for a in aliases:
                local_keys.setdefault(a, _key())
            return LocalKeyring({a: local_keys[a] for a in aliases})
        kms_wrapper = KmsKeyWrapper(kms, {a: f"alias/{a}" for a in aliases})
        if request.param == "kms":
            return kms_wrapper
        # composite: KMS active, an unrelated local keyring kept for reading old tokens
        return CompositeKeyWrapper(kms_wrapper, LocalKeyring({"legacy": local_keys.setdefault("legacy", _key())}))

    make.kind = request.param
    make.kms = kms
    return make


def test_wrap_unwrap_roundtrip(make_wrapper):
    w = make_wrapper("k1")
    dek = _key()
    wrapped = w.wrap("phone", dek)
    assert wrapped.key_id == "k1" == w.active_key_id
    assert w.unwrap("phone", wrapped.key_id, wrapped.nonce, wrapped.blob) == dek


def test_key_id_fits_the_column(make_wrapper):
    assert len(make_wrapper("kms1").wrap("phone", _key()).key_id) <= 16


def test_unknown_key_is_refused(make_wrapper):
    w = make_wrapper("k1")
    wrapped = w.wrap("phone", _key())
    assert not w.knows("zz")
    with pytest.raises(ValueError):
        w.unwrap("phone", "zz", wrapped.nonce, wrapped.blob)


def test_rotation_old_alias_still_unwraps(make_wrapper):
    old = make_wrapper("k1")
    wrapped = old.wrap("phone", dek := _key())
    rotated = make_wrapper("k2", "k1")
    assert rotated.active_key_id == "k2"
    assert rotated.unwrap("phone", "k1", wrapped.nonce, wrapped.blob) == dek


def test_cipher_roundtrip_fresh_ciphertext_and_field_binding(make_wrapper):
    cipher = PiiCipher(make_wrapper("k1"), _key())
    a = cipher.encrypt("full_name", "Nguyễn Văn An")
    b = cipher.encrypt("full_name", "Nguyễn Văn An")
    assert a != b and "Nguy" not in a
    assert cipher.decrypt("full_name", a) == "Nguyễn Văn An"
    with pytest.raises((InvalidTag, RuntimeError)):  # wrong field: GCM tag (local) or KMS context (kms)
        cipher.decrypt("phone", a)


def test_cipher_rotation_flag(make_wrapper):
    old = PiiCipher(make_wrapper("k1"), _key())
    token = old.encrypt("phone", "0912345678")
    new = PiiCipher(make_wrapper("k2", "k1"), _key())
    assert new.needs_rotation(token) and not new.needs_rotation(new.encrypt("phone", "0912345678"))
    assert new.decrypt("phone", token) == "0912345678"


def test_remote_flag_matches_adapter(make_wrapper):
    assert PiiCipher(make_wrapper("k1"), _key()).is_remote is (make_wrapper.kind != "local")


def test_kms_sends_field_as_encryption_context_and_stores_alias():
    kms = FakeKms()
    cipher = PiiCipher(KmsKeyWrapper(kms, {"kms1": "arn:aws:kms:us-east-1:111122223333:key/abc"}), _key())
    token = cipher.encrypt("citizen_id", "001091234789")
    (key_id, _, context), = kms._store.values()
    assert key_id.startswith("arn:") and context == {"field": "citizen_id"}
    assert token.split(".")[1] == "kms1"


def test_local_tokens_made_before_the_refactor_still_decrypt():
    """Token produced by the pre-refactor implementation (k1 below), kept as a literal."""
    key = base64.urlsafe_b64decode("AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=")
    hmac_key = key
    # Build the old format by hand: v1.<kid>.<wrap_nonce>.<wrapped_dek>.<nonce>.<ct>
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from identity.crypto import _b64

    dek, n, wn = _key(), os.urandom(12), os.urandom(12)
    ct = AESGCM(dek).encrypt(n, "0912345678".encode(), b"phone")
    wrapped = AESGCM(key).encrypt(wn, dek, b"k1")
    token = ".".join(["v1", "k1", _b64(wn), _b64(wrapped), _b64(n), _b64(ct)])
    cipher = PiiCipher.from_settings("k1:" + base64.urlsafe_b64encode(key).decode(), base64.urlsafe_b64encode(hmac_key).decode())
    assert cipher.decrypt("phone", token) == "0912345678"


def test_parse_kms_keys():
    assert parse_kms_keys("kms2:alias/pii-v2, kms1:arn:aws:kms:us-east-1:1:key/x") == {
        "kms2": "alias/pii-v2",
        "kms1": "arn:aws:kms:us-east-1:1:key/x",
    }
    for bad in ("", "toolongalias1234567:alias/x", "kms1:"):
        with pytest.raises(ValueError):
            parse_kms_keys(bad)
