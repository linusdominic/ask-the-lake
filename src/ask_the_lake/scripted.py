"""A deterministic model for tests, demos and the evaluation.

``ScriptedModel`` is a real Strands model provider: the agent's event loop calls
``stream`` exactly as it calls Bedrock, and executes the tool calls it returns with the
real tools. The only thing replaced is the decision making. The model plays back a
script, one tool call per turn, and then writes a final sentence from the last tool
result it was given.

It exists because the interesting behaviour of this system is what happens to a
statement after a model has written it, and that must be testable without a model.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any

from strands.models import Model
from strands.types.content import Messages
from strands.types.streaming import StreamEvent
from strands.types.tools import ToolSpec

Step = dict[str, Any]  # {"tool": "<name>", "input": {...}}


class ScriptError(ValueError):
    pass


def validate_script(script: Any, tool_names: tuple[str, ...]) -> list[Step]:
    if not isinstance(script, list) or not script:
        raise ScriptError("the scripted model needs a script: a list of {tool, input} steps")
    steps: list[Step] = []
    for step in script:
        if not isinstance(step, dict) or step.get("tool") not in tool_names:
            raise ScriptError(f"each step needs a tool, one of {', '.join(tool_names)}")
        tool_input = step.get("input", {})
        if not isinstance(tool_input, dict):
            raise ScriptError("a step's input must be an object")
        steps.append({"tool": step["tool"], "input": tool_input})
    if len(steps) > 12:
        raise ScriptError("a script has at most 12 steps")
    return steps


class ScriptedModel(Model):
    def __init__(self, script: list[Step]) -> None:
        self._script = script
        self._turn = 0
        self._config: dict[str, Any] = {"model_id": "scripted"}

    def update_config(self, **model_config: Any) -> None:
        self._config.update(model_config)

    def get_config(self) -> dict[str, Any]:
        return self._config

    async def structured_output(
        self, output_model: Any, prompt: Messages, system_prompt: str | None = None, **kwargs: Any
    ) -> AsyncGenerator[dict[str, Any], None]:
        raise NotImplementedError("the scripted model does not produce structured output")
        yield {}

    async def stream(
        self,
        messages: Messages,
        tool_specs: list[ToolSpec] | None = None,
        system_prompt: str | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[StreamEvent]:
        turn = self._turn
        self._turn += 1
        yield {"messageStart": {"role": "assistant"}}
        if turn < len(self._script):
            step = self._script[turn]
            yield {
                "contentBlockStart": {"start": {"toolUse": {"toolUseId": f"scripted-{turn + 1}", "name": step["tool"]}}}
            }
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(step["input"])}}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "tool_use"}}
        else:
            yield {"contentBlockStart": {"start": {}}}
            yield {"contentBlockDelta": {"delta": {"text": _closing_sentence(messages)}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "end_turn"}}
        yield {
            "metadata": {"usage": {"inputTokens": 0, "outputTokens": 0, "totalTokens": 0}, "metrics": {"latencyMs": 0}}
        }


def _last_tool_result(messages: Messages) -> dict[str, Any] | None:
    for message in reversed(messages):
        for block in reversed(message.get("content", [])):
            tool_result = block.get("toolResult")
            if tool_result is None:
                continue
            for item in tool_result.get("content", []):
                text = item.get("text")
                if text is None:
                    continue
                try:
                    parsed = json.loads(text)
                except ValueError:
                    return {"text": text}
                return parsed if isinstance(parsed, dict) else {"value": parsed}
    return None


def _closing_sentence(messages: Messages) -> str:
    result = _last_tool_result(messages)
    if result is None:
        return "No tool was called."
    if result.get("decision") == "allowed":
        rows = result.get("rows") or []
        first = f" First row: {json.dumps(rows[0])}." if rows else ""
        scope = f" {result['scope']}." if result.get("scope") else ""
        return f"The query returned {result.get('row_count', len(rows))} row(s).{first}{scope}"
    if result.get("decision") in ("rejected", "failed"):
        return f"The query was not run: {result.get('message', 'no reason given')}"
    if "error" in result:
        return str(result["error"])
    return "Done. The last tool returned: " + json.dumps(result)[:300]
