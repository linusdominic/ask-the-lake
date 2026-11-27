"""The agent as an AgentCore Runtime service: POST /invocations and GET /ping on 8080.

The same container runs on AgentCore Runtime in production and under Docker Compose
locally. The request body is ``{"prompt": "..."}``. With ``LAKE_MODEL=scripted`` it must
also carry ``"script"``, the tool calls the scripted model will make.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any

from bedrock_agentcore import BedrockAgentCoreApp
from starlette.exceptions import HTTPException

from ask_the_lake.agent import ask, build_model
from ask_the_lake.config import Settings
from ask_the_lake.governance import AccessDenied
from ask_the_lake.identity import TokenError, bearer_token
from ask_the_lake.scripted import ScriptError, validate_script
from ask_the_lake.services import Services, build_services
from ask_the_lake.tools import TOOL_NAMES

logger = logging.getLogger("ask_the_lake.runtime")
app = BedrockAgentCoreApp()


@lru_cache(maxsize=1)
def services() -> Services:
    return build_services(Settings.from_env())


@app.entrypoint
def invoke(payload: dict[str, Any], context: Any) -> dict[str, Any]:
    svc = services()
    headers = context.request_headers or {}
    try:
        caller = svc.verifier.verify(bearer_token(headers.get("Authorization")))
    except TokenError as err:
        raise HTTPException(status_code=401, detail=str(err)) from err
    try:
        group = svc.policy.resolve_group(caller.groups)
    except AccessDenied as err:
        raise HTTPException(status_code=403, detail=str(err)) from err

    prompt = payload.get("prompt") if isinstance(payload, dict) else None
    if not isinstance(prompt, str) or not prompt.strip():
        raise HTTPException(status_code=400, detail="the request body needs a 'prompt'")

    script = None
    if svc.settings.model == "scripted":
        try:
            script = validate_script(payload.get("script"), TOOL_NAMES)
        except ScriptError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err
    elif "script" in payload:
        raise HTTPException(status_code=400, detail="'script' is only accepted when LAKE_MODEL=scripted")

    tools = svc.tools_for(caller, channel="agent", question=prompt)
    result = ask(build_model(svc.settings, script), tools, prompt)
    logger.info("answered subject=%s group=%s queries=%d", caller.subject, group, len(result["queries"]))
    return {"model": svc.settings.model, "caller": {"subject": caller.subject, "data_group": group}, **result}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    services()  # fail at start-up, not on the first request, if the configuration is wrong
    app.run()


if __name__ == "__main__":
    main()
