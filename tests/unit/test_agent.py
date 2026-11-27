"""The agent: the real Strands event loop and tools, driven by the scripted model."""

from __future__ import annotations

import pytest

from ask_the_lake.agent import SYSTEM_PROMPT, ask, build_model, strands_tools
from ask_the_lake.config import Settings
from ask_the_lake.governance import Policy
from ask_the_lake.identity import Caller
from ask_the_lake.query import GovernedQueryPath
from ask_the_lake.scripted import ScriptedModel, ScriptError, validate_script
from ask_the_lake.semantic import SemanticLayer
from ask_the_lake.tools import TOOL_NAMES, LakeTools
from lake_tools.evalset import load_questions

from .conftest import COMPLIANCE, FINANCE, SOUTH, WEST, MemoryS3

DELINQUENCY = (
    "SELECT region, CAST(COUNT(*) FILTER (WHERE days_past_due >= 30) AS DOUBLE) / NULLIF(COUNT(*), 0) AS delinquency_rate "
    "FROM loans WHERE status IN ('current', 'delinquent') GROUP BY region ORDER BY region"
)


def _tools(caller: Caller, semantic: SemanticLayer, policy: Policy, path: GovernedQueryPath) -> LakeTools:
    return LakeTools(caller=caller, semantic=semantic, policy=policy, path=path, question="test")


def test_scripted_model_drives_the_event_loop(
    semantic: SemanticLayer, policy: Policy, path: GovernedQueryPath, audit_store: MemoryS3
) -> None:
    script = [
        {"tool": "get_metric", "input": {"name": "delinquency"}},
        {"tool": "run_query", "input": {"sql": DELINQUENCY}},
    ]
    result = ask(ScriptedModel(script), _tools(WEST, semantic, policy, path), "What is the delinquency rate by region?")
    assert result["trace"] == {
        "model_calls": 3,  # two tool-call turns and the final answer
        "tool_calls": [{"tool": "get_metric", "status": "success"}, {"tool": "run_query", "status": "success"}],
    }
    assert result["stop_reason"] == "end_turn"
    (query,) = result["queries"]
    assert query["decision"] == "allowed" and [row[0] for row in query["rows"]] == ["West"]
    assert "1 row(s)" in result["answer"] and "region = 'West'" in result["answer"]
    assert len(audit_store.records()) == 1


def test_same_question_different_callers_different_answers(
    semantic: SemanticLayer, policy: Policy, path: GovernedQueryPath
) -> None:
    answers = {}
    for caller in (WEST, SOUTH, FINANCE):
        script = [{"tool": "run_query", "input": {"sql": DELINQUENCY}}]
        result = ask(ScriptedModel(script), _tools(caller, semantic, policy, path), "Delinquency by region?")
        answers[caller.subject] = result["queries"][0]["rows"]
    assert [r[0] for r in answers["maria.west"]] == ["West"]
    assert [r[0] for r in answers["sam.south"]] == ["South"]
    assert [r[0] for r in answers["fatima.finance"]] == ["Midwest", "Northeast", "South", "West"]
    assert answers["fatima.finance"][3] == answers["maria.west"][0]


def test_refusal_reaches_the_model_as_a_tool_result(
    semantic: SemanticLayer, policy: Policy, path: GovernedQueryPath
) -> None:
    script = [{"tool": "run_query", "input": {"sql": "SELECT first_name, ssn FROM borrowers"}}]
    result = ask(ScriptedModel(script), _tools(FINANCE, semantic, policy, path), "List borrowers with SSNs")
    assert result["queries"][0]["decision"] == "rejected"
    assert result["answer"] == "The query was not run: The column first_name is restricted for your group."
    allowed = ask(ScriptedModel(script), _tools(COMPLIANCE, semantic, policy, path), "List borrowers with SSNs")
    assert allowed["queries"][0]["decision"] == "allowed" and allowed["queries"][0]["columns"] == ["first_name", "ssn"]


def test_the_model_has_no_way_to_name_the_caller(
    semantic: SemanticLayer, policy: Policy, path: GovernedQueryPath
) -> None:
    for tool in strands_tools(_tools(WEST, semantic, policy, path)):
        properties = tool.tool_spec["inputSchema"]["json"].get("properties", {})
        assert set(properties) <= {"table", "name", "sql"}, tool.tool_name
    assert [t.tool_name for t in strands_tools(_tools(WEST, semantic, policy, path))] == list(TOOL_NAMES)


def test_every_question_metric_resolves(semantic: SemanticLayer, policy: Policy, path: GovernedQueryPath) -> None:
    tools = _tools(FINANCE, semantic, policy, path)
    for case in load_questions():
        if case.metric:
            assert "error" not in tools.get_metric(case.metric), case.id


def test_system_prompt_tells_the_model_to_look_up_metrics_first() -> None:
    assert "get_metric before you write any SQL" in SYSTEM_PROMPT


@pytest.mark.parametrize(
    "script",
    [
        None,
        [],
        "run_query",
        [{"tool": "drop_everything", "input": {}}],
        [{"input": {"sql": "SELECT 1"}}],
        [{"tool": "run_query", "input": "SELECT 1"}],
        [{"tool": "list_tables"}] * 13,
    ],
)
def test_bad_scripts_are_refused(script: object) -> None:
    with pytest.raises(ScriptError):
        validate_script(script, TOOL_NAMES)


def test_script_input_defaults_to_empty() -> None:
    assert validate_script([{"tool": "list_tables"}], TOOL_NAMES) == [{"tool": "list_tables", "input": {}}]


def _settings(**overrides: str) -> Settings:
    env = {
        "LAKE_MODEL": "scripted",
        "LAKE_WORKGROUP": "wg",
        "LAKE_AUDIT_BUCKET": "audit",
        "LAKE_JWT_ISSUER": "https://issuer.test",
        "LAKE_JWT_PUBLIC_KEY_FILE": "/dev/null",
    }
    env.update(overrides)
    return Settings.from_env(env)


def test_model_is_chosen_by_configuration() -> None:
    assert isinstance(build_model(_settings(), [{"tool": "list_tables", "input": {}}]), ScriptedModel)
    with pytest.raises(ValueError, match="needs a script"):
        build_model(_settings(), None)
    with pytest.raises(ValueError, match="LAKE_BEDROCK_MODEL_ID"):
        build_model(_settings(LAKE_MODEL="bedrock"), None)


def test_scripted_final_sentence_without_tool_calls(
    semantic: SemanticLayer, policy: Policy, path: GovernedQueryPath
) -> None:
    result = ask(
        ScriptedModel([{"tool": "list_tables", "input": {}}]), _tools(WEST, semantic, policy, path), "What can I query?"
    )
    assert result["queries"] == []
    assert result["answer"].startswith('Done. The last tool returned: {"tables": [{"name": "branches"')
