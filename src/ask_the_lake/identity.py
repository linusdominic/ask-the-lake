"""Who is asking. The caller is a verified JWT: a subject and a list of groups.

In production the token comes from the Cognito user pool and AgentCore Runtime has
already checked it before the request reaches this code. It is verified again here
against the issuer's keys, so the governed path never trusts a header it did not check.
Locally the issuer is a development key pair created by ``make deploy``.

The model never sees the token and cannot change the caller: identity is bound to the
tools when they are built, not passed as a tool argument.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import jwt

ALGORITHMS = ["RS256"]


class TokenError(Exception):
    """The request carries no usable identity. Maps to HTTP 401."""


@dataclass(frozen=True)
class Caller:
    subject: str
    groups: tuple[str, ...]

    @property
    def session_name(self) -> str:
        """The subject in the form STS accepts as a role session name."""
        return re.sub(r"[^\w+=,.@-]", "-", self.subject)[:64] or "caller"


def bearer_token(header: str | None) -> str:
    if not header:
        raise TokenError("missing Authorization header")
    scheme, _, token = header.strip().partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise TokenError("the Authorization header must be 'Bearer <token>'")
    return token.strip()


class TokenVerifier:
    def __init__(
        self,
        *,
        issuer: str,
        groups_claim: str,
        audience: str | None = None,
        public_key_pem: str | None = None,
        jwks_url: str | None = None,
        leeway_seconds: int = 30,
    ) -> None:
        if (public_key_pem is None) == (jwks_url is None):
            raise ValueError("give exactly one of public_key_pem and jwks_url")
        self._issuer = issuer
        self._audience = audience
        self._groups_claim = groups_claim
        self._public_key = public_key_pem
        self._jwks = jwt.PyJWKClient(jwks_url) if jwks_url else None
        self._leeway = leeway_seconds

    def verify(self, token: str) -> Caller:
        return self.caller_from_claims(self.claims(token))

    def claims(self, token: str) -> dict[str, Any]:
        try:
            key: Any = self._public_key
            if self._jwks is not None:
                key = self._jwks.get_signing_key_from_jwt(token).key
            claims: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=ALGORITHMS,
                issuer=self._issuer,
                leeway=self._leeway,
                options={"require": ["exp", "iss", "sub"], "verify_aud": False},
            )
        except jwt.PyJWTError as err:
            raise TokenError(f"invalid token: {err}") from err
        if self._audience is not None:
            # Cognito puts the app client in "aud" on ID tokens and in "client_id" on access tokens.
            audiences = claims.get("aud", claims.get("client_id"))
            if self._audience not in ([audiences] if isinstance(audiences, str) else list(audiences or [])):
                raise TokenError("invalid token: wrong audience")
        return claims

    def caller_from_claims(self, claims: dict[str, Any]) -> Caller:
        raw = claims.get(self._groups_claim, [])
        if isinstance(raw, str):
            raw = raw.replace(",", " ").split()
        if not isinstance(raw, list) or not all(isinstance(g, str) for g in raw):
            raise TokenError(f"invalid token: the {self._groups_claim} claim must be a list of group names")
        return Caller(subject=str(claims["sub"]), groups=tuple(raw))
