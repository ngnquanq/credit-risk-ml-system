"""Signing key rotation seen from the API (W2): the real PyJWKClient cache against a JWKS that changes over time."""

import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

import jwt.jwk_set_cache as jwk_set_cache
from entrypoints.api.security import InvalidToken, TokenVerifier, _keycloak_key_resolver

ISSUER = "https://auth.test/realms/customers"
TTL = 300
OLD, NEW = "kid-old", "kid-new"
KEYS = {k: rsa.generate_private_key(public_exponent=65537, key_size=2048) for k in (OLD, NEW)}


def _jwk(kid):
    return {**jwt.algorithms.RSAAlgorithm.to_jwk(KEYS[kid].public_key(), as_dict=True), "kid": kid, "use": "sig", "alg": "RS256"}


def _token(kid):
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": ["credit-api"], "sub": "cust-1", "iat": now, "exp": now + 300,
              "realm_access": {"roles": ["applicant"]}}
    return jwt.encode(claims, KEYS[kid], algorithm="RS256", headers={"kid": kid})


@pytest.fixture
def world(monkeypatch):
    """published: kids in the JWKS right now. fetches: how many times the API asked. clock: seconds added to monotonic time."""
    state = {"published": [OLD], "fetches": 0, "clock": 0.0}
    real_monotonic = time.monotonic

    def fetch_data(self):
        state["fetches"] += 1
        data = {"keys": [_jwk(k) for k in state["published"]]}
        if self.jwk_set_cache is not None:  # the real fetch_data fills the cache like this
            self.jwk_set_cache.put(data)
        return data
        return data

    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", fetch_data)
    monkeypatch.setattr(jwk_set_cache.time, "monotonic", lambda: real_monotonic() + state["clock"])
    state["verifier"] = TokenVerifier([ISSUER], "credit-api", key_resolver=_keycloak_key_resolver(TTL), jwks_ttl_seconds=TTL)
    return state


def test_new_kid_is_accepted_after_a_jwks_refetch(world):
    assert world["verifier"].verify(_token(OLD)).realm == "customers"
    world["published"] = [OLD, NEW]  # step 1: new provider added, old one still active or passive
    before = world["fetches"]
    assert world["verifier"].verify(_token(NEW)).sub == "cust-1"  # unknown kid triggers one refetch, no restart
    assert world["fetches"] == before + 1
    assert world["verifier"].verify(_token(OLD)).sub == "cust-1"  # tokens minted before the rotation still validate


def test_removed_kid_is_rejected_once_the_cache_expires(world):
    world["published"] = [OLD, NEW]
    world["verifier"].verify(_token(OLD))
    world["published"] = [NEW]  # old provider disabled
    # Within the cache lifetime the API may still accept the old kid: this is why disabling waits for the token lifetime
    # and why a compromise needs the JWKS cache (300 s) to run out too.
    world["verifier"].verify(_token(OLD))
    world["clock"] = TTL + 1
    with pytest.raises(InvalidToken):
        world["verifier"].verify(_token(OLD))
    assert world["verifier"].verify(_token(NEW)).sub == "cust-1"


def test_unknown_kid_never_validates(world):
    rogue = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = int(time.time())
    forged = jwt.encode({"iss": ISSUER, "aud": ["credit-api"], "sub": "x", "iat": now, "exp": now + 300,
                         "realm_access": {"roles": ["applicant"]}}, rogue, algorithm="RS256", headers={"kid": "kid-rogue"})
    with pytest.raises(InvalidToken):
        world["verifier"].verify(forged)


def test_key_with_the_right_kid_but_wrong_material_is_rejected(world):
    rogue = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = int(time.time())
    forged = jwt.encode({"iss": ISSUER, "aud": ["credit-api"], "sub": "x", "iat": now, "exp": now + 300,
                         "realm_access": {"roles": ["applicant"]}}, rogue, algorithm="RS256", headers={"kid": OLD})
    with pytest.raises(InvalidToken):
        world["verifier"].verify(forged)
