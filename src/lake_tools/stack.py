"""Access to the local stack for the tools in this package.

Every tool that speaks an AWS protocol calls ``require_emulator`` first. It refuses to
continue unless the endpoint is a loopback address and the credentials are the dummy
pair, so these tools cannot touch a real account even when run outside the Makefile.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import boto3

ROOT = Path(__file__).resolve().parents[2]
RUN_DIR = ROOT / ".run"
ISSUER_DIR = RUN_DIR / "dev-issuer"

DEV_ISSUER = "https://dev-issuer.ask-the-lake.test"
DEV_AUDIENCE = "ask-the-lake"
GROUPS_CLAIM = "cognito:groups"


class StackError(RuntimeError):
    pass


def require_emulator() -> str:
    endpoint = os.environ.get("AWS_ENDPOINT_URL", "")
    if not re.fullmatch(r"http://(localhost|127\.0\.0\.1):\d{2,5}", endpoint):
        raise StackError(f"AWS_ENDPOINT_URL must be a loopback emulator address, got '{endpoint}'. Use the Makefile.")
    if os.environ.get("AWS_ACCESS_KEY_ID") != "test" or os.environ.get("AWS_SECRET_ACCESS_KEY") != "test":
        raise StackError("AWS credentials must be the dummy pair test/test. Use the Makefile.")
    for name in ("AWS_PROFILE", "AWS_SESSION_TOKEN", "AWS_ROLE_ARN"):
        if os.environ.get(name):
            raise StackError(f"{name} must be unset. Use the Makefile.")
    return endpoint


def client(service: str) -> Any:
    endpoint = require_emulator()
    return boto3.client(
        service,
        endpoint_url=endpoint,
        aws_access_key_id="test",
        aws_secret_access_key="test",  # noqa: S106 - the emulator's dummy pair
        region_name=os.environ.get("AWS_REGION", "us-east-1"),
    )


def outputs() -> dict[str, Any]:
    path = RUN_DIR / "outputs.json"
    if not path.exists():
        raise StackError("no .run/outputs.json: run `make deploy` first")
    return {name: entry["value"] for name, entry in json.loads(path.read_text()).items()}


def agent_url() -> str:
    return os.environ.get("LAKE_AGENT_URL", "http://localhost:45681").rstrip("/")


def mcp_url() -> str:
    return os.environ.get("LAKE_MCP_URL", "http://localhost:45682/mcp")
