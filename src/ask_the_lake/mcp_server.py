"""The same five tools as an MCP server (streamable HTTP, stateless).

Other agents and BI tools reach the lake through this server and get the governed query
path the agent uses: the caller is the verified bearer token, never a tool argument. In
production it sits behind AgentCore Gateway, which passes the caller's token through.
"""

from __future__ import annotations

import json
import logging
import os
from functools import lru_cache
from typing import Any

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from ask_the_lake.config import Settings
from ask_the_lake.identity import TokenError, TokenVerifier
from ask_the_lake.services import Services, build_services
from ask_the_lake.tools import DESCRIPTIONS, LakeTools

logger = logging.getLogger("ask_the_lake.mcp")


@lru_cache(maxsize=1)
def services() -> Services:
    return build_services(Settings.from_env())


class _Verifier:
    """Adapts the project's JWT verifier to the MCP SDK's TokenVerifier protocol."""

    def __init__(self, verifier: TokenVerifier) -> None:
        self._verifier = verifier

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            claims = self._verifier.claims(token)
            caller = self._verifier.caller_from_claims(claims)
        except TokenError:
            return None
        return AccessToken(
            token=token,
            client_id=str(claims.get("client_id") or claims.get("aud") or caller.subject),
            scopes=[],
            expires_at=int(claims["exp"]),
            subject=caller.subject,
            claims=claims,
        )


def _tools() -> LakeTools:
    svc = services()
    token = get_access_token()
    if token is None or token.claims is None:
        raise PermissionError("no verified caller on this request")
    caller = svc.verifier.caller_from_claims(token.claims)
    return svc.tools_for(caller, channel="mcp")


def _compact(result: dict[str, Any]) -> str:
    return json.dumps(result, separators=(",", ":"), default=str)


def build_server() -> MCPServer:
    svc = services()
    server = MCPServer(
        "ask-the-lake",
        instructions="Governed access to Wrenfield Lending's data lake. Look up a metric before writing SQL.",
        token_verifier=_Verifier(svc.verifier),
        auth=AuthSettings(issuer_url=svc.settings.jwt_issuer, resource_server_url=None),  # type: ignore[arg-type]
    )

    @server.tool(description=DESCRIPTIONS["list_tables"])
    def list_tables() -> str:
        return _compact(_tools().list_tables())

    @server.tool(description=DESCRIPTIONS["describe_table"])
    def describe_table(table: str) -> str:
        return _compact(_tools().describe_table(table))

    @server.tool(description=DESCRIPTIONS["list_metrics"])
    def list_metrics() -> str:
        return _compact(_tools().list_metrics())

    @server.tool(description=DESCRIPTIONS["get_metric"])
    def get_metric(name: str) -> str:
        return _compact(_tools().get_metric(name))

    @server.tool(description=DESCRIPTIONS["run_query"])
    def run_query(sql: str) -> str:
        return _compact(_tools().run_query(sql))

    return server


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    allowed_hosts = [h.strip() for h in os.environ.get("LAKE_MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
    app = build_server().streamable_http_app(
        stateless_http=True,
        json_response=True,
        host="0.0.0.0",  # noqa: S104 - a container port; the network decides who can reach it
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=bool(allowed_hosts), allowed_hosts=allowed_hosts
        ),
    )
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("LAKE_MCP_PORT", "8000")), log_level="info")  # noqa: S104


if __name__ == "__main__":
    main()
