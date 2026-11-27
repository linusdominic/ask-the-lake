"""Token verification: only a correctly signed, current token from the issuer names a caller."""

from __future__ import annotations

import base64
import datetime as dt
import json

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from ask_the_lake.identity import Caller, TokenError, TokenVerifier, bearer_token

ISSUER = "https://issuer.test"


def _keypair() -> tuple[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    public = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    return private.decode(), public.decode()


PRIVATE, PUBLIC = _keypair()
OTHER_PRIVATE, _ = _keypair()


def _token(key: str = PRIVATE, **overrides: object) -> str:
    now = dt.datetime.now(dt.UTC)
    claims: dict[str, object] = {
        "iss": ISSUER,
        "aud": "ask-the-lake",
        "sub": "maria.west",
        "cognito:groups": ["analysts-west", "employees"],
        "exp": int((now + dt.timedelta(minutes=5)).timestamp()),
    }
    claims.update(overrides)
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, key, algorithm="RS256")


@pytest.fixture
def verifier() -> TokenVerifier:
    return TokenVerifier(issuer=ISSUER, audience="ask-the-lake", groups_claim="cognito:groups", public_key_pem=PUBLIC)


def test_valid_token(verifier: TokenVerifier) -> None:
    assert verifier.verify(_token()) == Caller("maria.west", ("analysts-west", "employees"))


def test_access_token_with_client_id(verifier: TokenVerifier) -> None:
    assert verifier.verify(_token(aud=None, client_id="ask-the-lake")).subject == "maria.west"


def test_groups_as_a_string(verifier: TokenVerifier) -> None:
    assert verifier.verify(_token(**{"cognito:groups": "finance, employees"})).groups == ("finance", "employees")


def test_no_groups_claim_means_no_groups(verifier: TokenVerifier) -> None:
    assert verifier.verify(_token(**{"cognito:groups": None})).groups == ()


@pytest.mark.parametrize(
    "token",
    [
        _token(key=OTHER_PRIVATE),
        _token(iss="https://someone-else.test"),
        _token(aud="another-app"),
        _token(exp=int((dt.datetime.now(dt.UTC) - dt.timedelta(hours=1)).timestamp())),
        _token(sub=None),
        _token(exp=None),
        _token(**{"cognito:groups": {"finance": True}}),
        "not-a-token",
        "",
    ],
    ids=[
        "wrong-key",
        "wrong-issuer",
        "wrong-audience",
        "expired",
        "no-subject",
        "no-expiry",
        "groups-not-a-list",
        "garbage",
        "empty",
    ],
)
def test_invalid_tokens(verifier: TokenVerifier, token: str) -> None:
    with pytest.raises(TokenError):
        verifier.verify(token)


def test_unsigned_token_is_refused(verifier: TokenVerifier) -> None:
    def part(value: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    payload = {"iss": ISSUER, "aud": "ask-the-lake", "sub": "x", "cognito:groups": ["compliance"], "exp": 4102444800}
    with pytest.raises(TokenError):
        verifier.verify(f"{part({'alg': 'none', 'typ': 'JWT'})}.{part(payload)}.")


def test_hmac_token_signed_with_the_public_key_is_refused(verifier: TokenVerifier) -> None:
    """The classic algorithm-confusion attack: HS256 with the RSA public key as the secret."""

    def part(value: bytes) -> str:
        return base64.urlsafe_b64encode(value).rstrip(b"=").decode()

    import hashlib
    import hmac

    header = part(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    body = part(
        json.dumps(
            {"iss": ISSUER, "aud": "ask-the-lake", "sub": "x", "cognito:groups": ["compliance"], "exp": 4102444800}
        ).encode()
    )
    signature = part(hmac.new(PUBLIC.encode(), f"{header}.{body}".encode(), hashlib.sha256).digest())
    with pytest.raises(TokenError):
        verifier.verify(f"{header}.{body}.{signature}")


@pytest.mark.parametrize("header", [None, "", "Basic abc", "Bearer", "Bearer   ", "token abc"])
def test_bearer_header_must_be_well_formed(header: str | None) -> None:
    with pytest.raises(TokenError):
        bearer_token(header)


def test_bearer_header() -> None:
    assert bearer_token("Bearer abc.def.ghi") == "abc.def.ghi"
    assert bearer_token("bearer abc") == "abc"


def test_session_name_is_safe_for_sts() -> None:
    assert Caller("maria west/üser@wrenfield.example", ()).session_name == "maria-west-üser@wrenfield.example"[:64]
    assert Caller("", ()).session_name == "caller"


def test_verifier_needs_exactly_one_key_source() -> None:
    with pytest.raises(ValueError, match="exactly one"):
        TokenVerifier(issuer=ISSUER, groups_claim="g")
    with pytest.raises(ValueError, match="exactly one"):
        TokenVerifier(issuer=ISSUER, groups_claim="g", public_key_pem=PUBLIC, jwks_url="https://x.test/jwks")
