"""End-to-end tests against the running local stack. Run them with `make e2e`.

They need the emulator, the deployed lake, the agent and the MCP server. The Makefile
supplies the sandbox environment; `lake_tools.stack.require_emulator` refuses anything else.
"""

from __future__ import annotations

from typing import Any

import pytest

from lake_tools import client as stack_client
from lake_tools.devtokens import token_for
from lake_tools.evalset import load_questions
from lake_tools.stack import client, outputs, require_emulator


@pytest.fixture(scope="session", autouse=True)
def _sandbox() -> None:
    require_emulator()


@pytest.fixture(scope="session")
def out() -> dict[str, Any]:
    return outputs()


@pytest.fixture(scope="session")
def aws() -> dict[str, Any]:
    return {name: client(name) for name in ("s3", "glue", "athena")}


@pytest.fixture(scope="session")
def expected() -> dict[str, Any]:
    return {case.case_id: case for case in load_questions()}


def ask(persona: str, prompt: str, *steps: dict[str, Any]) -> dict[str, Any]:
    return stack_client.ask(token_for(persona), prompt, list(steps))


def run_query(sql: str) -> dict[str, Any]:
    return stack_client.run_query_step(sql)
