"""HTTP clients for the running stack: the agent's /invocations and the MCP server."""

from __future__ import annotations

import json
from typing import Any

import httpx
import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from lake_tools.stack import agent_url, mcp_url

Step = dict[str, Any]


def run_query_step(sql: str) -> Step:
    return {"tool": "run_query", "input": {"sql": sql}}


def invoke(
    token: str | None, prompt: str, script: list[Step] | None = None, *, timeout: float = 120.0
) -> httpx.Response:
    """POST /invocations, the AgentCore Runtime contract."""
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    body: dict[str, Any] = {"prompt": prompt}
    if script is not None:
        body["script"] = script
    return httpx.post(f"{agent_url()}/invocations", headers=headers, json=body, timeout=timeout)


def ask(token: str, prompt: str, script: list[Step]) -> dict[str, Any]:
    response = invoke(token, prompt, script)
    response.raise_for_status()
    body: dict[str, Any] = response.json()
    return body


def _mcp_http(token: str | None) -> httpx2.AsyncClient:
    # The MCP SDK's streamable HTTP transport takes an httpx2 client.
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return httpx2.AsyncClient(headers=headers, timeout=60.0)


async def mcp_list_tools(token: str | None) -> list[str]:
    async with (
        _mcp_http(token) as http,
        streamable_http_client(mcp_url(), http_client=http) as streams,
        ClientSession(streams[0], streams[1]) as session,
    ):
        await session.initialize()
        return [t.name for t in (await session.list_tools()).tools]


async def mcp_call(token: str | None, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    async with (
        _mcp_http(token) as http,
        streamable_http_client(mcp_url(), http_client=http) as streams,
        ClientSession(streams[0], streams[1]) as session,
    ):
        await session.initialize()
        result = await session.call_tool(tool, arguments)
        text = "".join(getattr(block, "text", "") for block in result.content)
        parsed: dict[str, Any] = json.loads(text)
        return parsed
