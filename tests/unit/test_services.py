"""Wiring: settings, and which identity a query runs as."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from ask_the_lake.config import ConfigError, Settings
from ask_the_lake.services import AthenaAccess, build_services

from .conftest import ROOT, SOUTH, WEST

BASE = {
    "LAKE_MODEL": "scripted",
    "LAKE_WORKGROUP": "ask-the-lake",
    "LAKE_AUDIT_BUCKET": "audit-bucket",
    "LAKE_JWT_ISSUER": "https://issuer.test",
    "LAKE_JWT_JWKS_URL": "https://issuer.test/.well-known/jwks.json",
    "LAKE_POLICY_FILE": str(ROOT / "governance" / "policy.yaml"),
    "LAKE_SEMANTIC_DIR": str(ROOT / "semantic"),
}


class FakeSession:
    def __init__(self) -> None:
        self.assumed: list[dict[str, Any]] = []
        self.clients: list[tuple[str, dict[str, Any]]] = []

    def client(self, service: str, **kwargs: Any) -> Any:
        self.clients.append((service, kwargs))
        return self if service == "sts" else (service, kwargs)

    def assume_role(self, **kwargs: Any) -> dict[str, Any]:
        self.assumed.append(kwargs)
        expiry = dt.datetime.now(dt.UTC) + dt.timedelta(minutes=15)
        return {
            "Credentials": {
                "AccessKeyId": "AKIA-TEMP",
                "SecretAccessKey": "s",
                "SessionToken": "t",
                "Expiration": expiry,
            }
        }


def test_settings_defaults() -> None:
    settings = Settings.from_env(BASE)
    assert settings.model == "scripted" and settings.jwt_groups_claim == "cognito:groups"
    assert settings.limits.default_limit == 200 and settings.limits.max_limit == 1000
    assert settings.query_role_arn_template is None and settings.audit_prefix == "audit"
    assert Settings.from_env({k: v for k, v in BASE.items() if k != "LAKE_MODEL"}).model == "bedrock"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"LAKE_MODEL": "gpt"}, "LAKE_MODEL must be one of"),
        ({"LAKE_WORKGROUP": ""}, "LAKE_WORKGROUP is not set"),
        ({"LAKE_AUDIT_BUCKET": " "}, "LAKE_AUDIT_BUCKET is not set"),
        ({"LAKE_JWT_JWKS_URL": ""}, "exactly one of"),
        ({"LAKE_JWT_PUBLIC_KEY_FILE": "/tmp/key.pem"}, "exactly one of"),
        ({"LAKE_QUERY_ROLE_ARN_TEMPLATE": "arn:aws:iam::123456789012:role/fixed"}, "must contain {group}"),
    ],
)
def test_bad_settings_are_refused(change: dict[str, str], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        Settings.from_env({**BASE, **change})


def test_without_a_role_template_the_process_identity_is_used() -> None:
    session = FakeSession()
    access = AthenaAccess(Settings.from_env(BASE), "wrenfield_lake", session)
    access.runner_for(WEST, "analysts-west")
    access.runner_for(SOUTH, "analysts-south")
    assert session.assumed == [] and session.clients == [("athena", {})]


def test_with_a_role_template_each_query_runs_as_the_groups_role() -> None:
    session = FakeSession()
    template = "arn:aws:iam::123456789012:role/ask-the-lake-query-{group}"
    access = AthenaAccess(
        Settings.from_env({**BASE, "LAKE_QUERY_ROLE_ARN_TEMPLATE": template}), "wrenfield_lake", session
    )
    access.runner_for(WEST, "analysts-west")
    access.runner_for(WEST, "analysts-west")  # cached until shortly before it expires
    access.runner_for(SOUTH, "analysts-south")
    assert session.assumed == [
        {
            "RoleArn": "arn:aws:iam::123456789012:role/ask-the-lake-query-analysts-west",
            "RoleSessionName": "maria.west",
            "DurationSeconds": 900,
        },
        {
            "RoleArn": "arn:aws:iam::123456789012:role/ask-the-lake-query-analysts-south",
            "RoleSessionName": "sam.south",
            "DurationSeconds": 900,
        },
    ]
    athena_clients = [kwargs for service, kwargs in session.clients if service == "athena"]
    assert len(athena_clients) == 2 and athena_clients[0]["aws_access_key_id"] == "AKIA-TEMP"


def test_build_services_loads_policy_and_semantic_layer(tmp_path: Path) -> None:
    services = build_services(Settings.from_env(BASE), FakeSession())
    assert services.policy.database == "wrenfield_lake" and "loans" in services.semantic.tables
    tools = services.tools_for(WEST, channel="mcp", question="q")
    assert tools.channel == "mcp" and tools.result_rows == 50 and tools.caller is WEST
