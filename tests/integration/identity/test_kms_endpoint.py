"""KmsKeyWrapper against a real KMS API (AWS or the emulator). Skipped unless explicitly configured.

Run on the lab against the emulator:
  AWS_ENDPOINT_URL=https://<emulator>:<port> AWS_CA_BUNDLE=<ca.pem> AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=... \
  PII_KMS_KEY_ID=<key id or alias/name> pytest tests/integration/identity -q
"""

import os

import pytest
from identity import KmsKeyWrapper, PiiCipher

pytestmark = pytest.mark.skipif(
    not (os.getenv("AWS_ENDPOINT_URL") and os.getenv("PII_KMS_KEY_ID")),
    reason="set AWS_ENDPOINT_URL and PII_KMS_KEY_ID to run against a real KMS endpoint",
)


@pytest.fixture
def cipher():
    wrapper = KmsKeyWrapper.from_settings(f"kms1:{os.environ['PII_KMS_KEY_ID']}", os.getenv("AWS_DEFAULT_REGION", "us-east-1"))
    return PiiCipher(wrapper, os.urandom(32))


def test_roundtrip_through_kms(cipher):
    token = cipher.encrypt("citizen_id", "001091234789")
    assert token.split(".")[1] == "kms1"
    assert cipher.decrypt("citizen_id", token) == "001091234789"


def test_context_is_enforced_by_kms(cipher):
    token = cipher.encrypt("citizen_id", "001091234789")
    with pytest.raises(Exception):
        cipher.decrypt("phone", token)
