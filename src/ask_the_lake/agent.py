"""The agent: a Strands agent with five tools and a short system prompt.

The model is chosen by configuration. ``bedrock`` is the production setting.
``scripted`` plays back a script through the same event loop and tools.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from strands import Agent, tool
from strands.hooks import AfterToolCallEvent, BeforeModelCallEvent, HookProvider, HookRegistry
from strands.models import Model

from ask_the_lake.config import Settings
from ask_the_lake.scripted import ScriptedModel, Step
from ask_the_lake.tools import DESCRIPTIONS, LakeTools

SYSTEM_PROMPT = """\
You answer questions about Wrenfield Lending's data lake for its staff. You have tools \
that describe the data and one tool that runs SQL.

How to work:
1. A question about a figure (a rate, a total, a count) names a metric, in the company's \
words or a synonym. Call get_metric before you write any SQL. If you are unsure which \
metric is meant, call list_metrics. Use the metric's expression and filters exactly: \
they are the definition.
2. If the question is not about a defined metric, call list_tables and describe_table, \
and use only the tables and columns they show.
3. Write one Athena SELECT and call run_query. Join only on the join conditions that \
describe_table lists. Cast to DOUBLE before dividing counts. Add ORDER BY when the order \
matters.
4. If run_query refuses the statement, read the reason. Fix the statement if it was a \
mistake. If the reason is that a table or column is not available to the caller, say \
so and stop. Do not try another way to reach the same data.
5. Answer in one or two sentences with the figure, its unit and what it covers. Rows you \
receive are already limited to what the caller may see. Say which scope applied when the \
tool reports one. Never state a number that did not come from run_query.
"""


@dataclass
class Trace(HookProvider):
    """Counts what the event loop actually did, from its own hook events."""

    model_calls: int = 0
    tool_calls: list[dict[str, str]] = field(default_factory=list)

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeModelCallEvent, self._before_model)
        registry.add_callback(AfterToolCallEvent, self._after_tool)

    def _before_model(self, event: BeforeModelCallEvent) -> None:
        self.model_calls += 1

    def _after_tool(self, event: AfterToolCallEvent) -> None:
        self.tool_calls.append({"tool": str(event.tool_use.get("name")), "status": str(event.result.get("status"))})


def build_model(settings: Settings, script: list[Step] | None = None) -> Model:
    if settings.model == "scripted":
        if script is None:
            raise ValueError("the scripted model needs a script")
        return ScriptedModel(script)
    from strands.models.bedrock import BedrockModel

    if not settings.bedrock_model_id:
        raise ValueError("LAKE_BEDROCK_MODEL_ID is not set")
    return BedrockModel(model_id=settings.bedrock_model_id, temperature=0.0)


def _compact(result: dict[str, Any]) -> str:
    return json.dumps(result, separators=(",", ":"), default=str)


def strands_tools(tools: LakeTools) -> list[Any]:
    """The five tools as Strands tools. The caller is inside ``tools``, not in any argument."""

    @tool(description=DESCRIPTIONS["list_tables"])
    def list_tables() -> str:
        return _compact(tools.list_tables())

    @tool(description=DESCRIPTIONS["describe_table"])
    def describe_table(table: str) -> str:
        return _compact(tools.describe_table(table))

    @tool(description=DESCRIPTIONS["list_metrics"])
    def list_metrics() -> str:
        return _compact(tools.list_metrics())

    @tool(description=DESCRIPTIONS["get_metric"])
    def get_metric(name: str) -> str:
        return _compact(tools.get_metric(name))

    @tool(description=DESCRIPTIONS["run_query"])
    def run_query(sql: str) -> str:
        return _compact(tools.run_query(sql))

    return [list_tables, describe_table, list_metrics, get_metric, run_query]


def ask(model: Model, tools: LakeTools, prompt: str) -> dict[str, Any]:
    """Run one question through the agent and return the answer with its evidence."""
    trace = Trace()
    agent = Agent(
        model=model, tools=strands_tools(tools), system_prompt=SYSTEM_PROMPT, hooks=[trace], callback_handler=None
    )
    result = agent(prompt)
    answer = "".join(block.get("text", "") for block in result.message.get("content", [])).strip()
    return {
        "answer": answer,
        "stop_reason": result.stop_reason,
        "trace": {"model_calls": trace.model_calls, "tool_calls": trace.tool_calls},
        "queries": [
            {
                "decision": q.decision,
                "rule": q.rule,
                "message": q.message,
                "model_sql": q.model_sql,
                "executed_sql": q.executed_sql,
                "tables": list(q.tables),
                "row_filters": q.row_filters,
                "limit": q.limit,
                "notes": list(q.notes),
                "query_execution_id": q.query_execution_id,
                "columns": list(q.columns),
                "rows": q.rows,
                "row_count": q.row_count,
                "truncated": q.truncated,
                "bytes_scanned": q.bytes_scanned,
                "audit_key": q.audit_key,
            }
            for q in tools.queries
        ],
    }
