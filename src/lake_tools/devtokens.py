"""The development token issuer.

Production tokens come from the Cognito user pool. The local stack has its own issuer:
an RSA key pair under ``.run/dev-issuer``. The agent and the MCP server get the public
key and verify these tokens with the same code that verifies Cognito's, so identity is
a real signed JWT locally too, not a header someone typed.

    python -m lake_tools.devtokens init            create the key pair and .run/stack.env
    python -m lake_tools.devtokens mint west       print a token for a persona
"""

from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path
from typing import Any

import jwt
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from lake_tools.stack import DEV_AUDIENCE, DEV_ISSUER, GROUPS_CLAIM, ISSUER_DIR, ROOT, RUN_DIR, outputs

PERSONAS_FILE = ROOT / "eval" / "personas.yaml"


def ensure_keypair(directory: Path = ISSUER_DIR) -> None:
    private, public = directory / "private.pem", directory / "public.pem"
    if private.exists() and public.exists():
        return
    directory.mkdir(parents=True, exist_ok=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    private.chmod(0o600)
    public.write_bytes(
        key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    )


def write_stack_env() -> Path:
    """The settings the containers need, from the Terraform outputs."""
    out = outputs()
    path = RUN_DIR / "stack.env"
    path.write_text(
        "\n".join(
            [
                f"LAKE_WORKGROUP={out['workgroup_name']}",
                f"LAKE_AUDIT_BUCKET={out['audit_bucket']}",
                f"LAKE_JWT_ISSUER={DEV_ISSUER}",
                f"LAKE_JWT_AUDIENCE={DEV_AUDIENCE}",
                f"LAKE_JWT_GROUPS_CLAIM={GROUPS_CLAIM}",
                "",
            ]
        )
    )
    return path


def personas() -> dict[str, dict[str, Any]]:
    loaded: dict[str, dict[str, Any]] = yaml.safe_load(PERSONAS_FILE.read_text())["personas"]
    return loaded


def mint(
    subject: str,
    groups: list[str],
    *,
    ttl_seconds: int = 900,
    issuer: str = DEV_ISSUER,
    audience: str = DEV_AUDIENCE,
    private_key_pem: str | None = None,
) -> str:
    now = dt.datetime.now(dt.UTC)
    key = private_key_pem if private_key_pem is not None else (ISSUER_DIR / "private.pem").read_text()
    claims = {
        "iss": issuer,
        "aud": audience,
        "sub": subject,
        GROUPS_CLAIM: groups,
        "iat": int(now.timestamp()),
        "exp": int((now + dt.timedelta(seconds=ttl_seconds)).timestamp()),
    }
    return jwt.encode(claims, key, algorithm="RS256")


def token_for(persona: str, **kwargs: Any) -> str:
    spec = personas()[persona]
    return mint(spec["subject"], list(spec["groups"]), **kwargs)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    mint_parser = sub.add_parser("mint")
    mint_parser.add_argument("persona", choices=sorted(personas()))
    args = parser.parse_args()
    if args.command == "init":
        ensure_keypair()
        print(f"development issuer: {DEV_ISSUER} (keys in {ISSUER_DIR.relative_to(ROOT)})")
        print(f"app environment: {write_stack_env().relative_to(ROOT)}")
    else:
        print(token_for(args.persona))


if __name__ == "__main__":
    main()
