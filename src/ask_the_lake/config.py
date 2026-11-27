"""Settings, read once from the environment. See .env.example for every variable."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from ask_the_lake.guard import Limits

MODELS = ("bedrock", "scripted")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Settings:
    model: str
    bedrock_model_id: str
    workgroup: str
    audit_bucket: str
    audit_prefix: str
    policy_path: Path
    semantic_dir: Path
    jwt_issuer: str
    jwt_audience: str | None
    jwt_groups_claim: str
    jwt_jwks_url: str | None
    jwt_public_key_file: Path | None
    query_role_arn_template: str | None
    query_timeout_seconds: float
    tool_result_rows: int
    limits: Limits

    @staticmethod
    def from_env(env: dict[str, str] | None = None) -> Settings:
        e = dict(os.environ if env is None else env)

        def need(name: str) -> str:
            value = e.get(name, "").strip()
            if not value:
                raise ConfigError(f"{name} is not set")
            return value

        model = e.get("LAKE_MODEL", "bedrock").strip().lower()
        if model not in MODELS:
            raise ConfigError(f"LAKE_MODEL must be one of {', '.join(MODELS)}")
        jwks_url = e.get("LAKE_JWT_JWKS_URL", "").strip() or None
        key_file = e.get("LAKE_JWT_PUBLIC_KEY_FILE", "").strip() or None
        if (jwks_url is None) == (key_file is None):
            raise ConfigError("set exactly one of LAKE_JWT_JWKS_URL and LAKE_JWT_PUBLIC_KEY_FILE")
        template = e.get("LAKE_QUERY_ROLE_ARN_TEMPLATE", "").strip() or None
        if template is not None and "{group}" not in template:
            raise ConfigError("LAKE_QUERY_ROLE_ARN_TEMPLATE must contain {group}")

        return Settings(
            model=model,
            bedrock_model_id=e.get("LAKE_BEDROCK_MODEL_ID", "").strip(),
            workgroup=need("LAKE_WORKGROUP"),
            audit_bucket=need("LAKE_AUDIT_BUCKET"),
            audit_prefix=e.get("LAKE_AUDIT_PREFIX", "audit").strip("/"),
            policy_path=Path(e.get("LAKE_POLICY_FILE", "governance/policy.yaml")),
            semantic_dir=Path(e.get("LAKE_SEMANTIC_DIR", "semantic")),
            jwt_issuer=need("LAKE_JWT_ISSUER"),
            jwt_audience=e.get("LAKE_JWT_AUDIENCE", "").strip() or None,
            jwt_groups_claim=e.get("LAKE_JWT_GROUPS_CLAIM", "cognito:groups").strip(),
            jwt_jwks_url=jwks_url,
            jwt_public_key_file=Path(key_file) if key_file else None,
            query_role_arn_template=template,
            query_timeout_seconds=float(e.get("LAKE_QUERY_TIMEOUT_SECONDS", "30")),
            tool_result_rows=int(e.get("LAKE_TOOL_RESULT_ROWS", "50")),
            limits=Limits(
                default_limit=int(e.get("LAKE_DEFAULT_LIMIT", "200")),
                max_limit=int(e.get("LAKE_MAX_LIMIT", "1000")),
            ),
        )
