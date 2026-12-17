import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from medical_iot.api.auth import AUDIENCE, ISSUER, ApiError, Verifier


@pytest.fixture
def signing():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update(kid="test", alg="RS256", use="sig")
    return key, Verifier(lambda: {"keys": [jwk]})


def token(key, **changes):
    now = int(time.time())
    claims = dict(
        iss=ISSUER,
        aud=AUDIENCE,
        sub="user-1",
        iat=now,
        exp=now + 300,
        typ="Bearer",
        realm_access={"roles": ["viewer"]},
    )
    claims.update(changes)
    return "Bearer " + jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test"})


def test_valid_role(signing):
    key, verify = signing
    assert verify.verify(token(key)).rank == 1
    assert verify.verify(token(key, realm_access={"roles": ["administrator"]})).rank == 3


@pytest.mark.parametrize(
    "claims",
    [
        {"iss": "evil"},
        {"aud": "other"},
        {"exp": 1},
        {"nbf": 9999999999},
        {"typ": "ID"},
        {"sub": ""},
        {"realm_access": {"roles": "administrator"}},
    ],
)
def test_invalid_claims(signing, claims):
    key, verify = signing
    with pytest.raises(ApiError) as error:
        verify.verify(token(key, **claims))
    assert error.value.status == 401


def test_algorithm_and_signature(signing):
    key, verify = signing
    for value in (
        "Bearer " + jwt.encode({"sub": "x"}, "untrusted-secret" * 3, algorithm="HS256"),
        token(rsa.generate_private_key(public_exponent=65537, key_size=2048)),
        "",
        "Bearer " + ("x" * 9000),
    ):
        with pytest.raises(ApiError):
            verify.verify(value)


def test_key_failure_fails_closed(signing):
    key, _ = signing

    def fail():
        raise ValueError("offline")

    with pytest.raises(ApiError) as error:
        Verifier(fail).verify(token(key))
    assert error.value.status == 503


def test_unknown_key_refresh_is_bounded(signing):  # noqa: F811
    key, verify = signing
    original = verify.fetch
    calls = []

    def fetch():
        calls.append(True)
        return original()

    verify.fetch = fetch
    verify.verify(token(key))
    raw = token(key)[7:]
    claims = jwt.decode(raw, options={"verify_signature": False})
    unknown = "Bearer " + jwt.encode(claims, key, algorithm="RS256", headers={"kid": "unknown"})
    for _ in range(10):
        with pytest.raises(ApiError):
            verify.verify(unknown)
    assert len(calls) == 1


def test_malformed_key_document_fails_closed(signing):  # noqa: F811
    key, _ = signing
    with pytest.raises(ApiError) as error:
        Verifier(lambda: {"keys": ["invalid"]}).verify(token(key))
    assert error.value.status == 503


def test_readiness_warms_verified_cache_but_never_uses_expired_keys(signing):
    key, verifier = signing
    verifier.warm()

    def offline():
        raise ValueError("issuer offline")

    verifier.fetch = offline
    assert verifier.verify(token(key)).rank == 1
    verifier.loaded -= 301
    verifier.attempted -= 6
    with pytest.raises(ApiError) as error:
        verifier.warm()
    assert error.value.status == 503
    with pytest.raises(ApiError) as error:
        verifier.verify(token(key))
    assert error.value.status == 503
