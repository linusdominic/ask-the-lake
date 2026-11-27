"""The tools: what each caller is shown, and how small the results are."""

from __future__ import annotations

import json

from ask_the_lake.governance import Policy
from ask_the_lake.identity import Caller
from ask_the_lake.query import GovernedQueryPath
from ask_the_lake.semantic import SemanticLayer
from ask_the_lake.tools import DESCRIPTIONS, TOOL_NAMES, LakeTools

from .conftest import COMPLIANCE, FINANCE, WEST


def _tools(
    caller: Caller, semantic: SemanticLayer, policy: Policy, path: GovernedQueryPath, **kwargs: int
) -> LakeTools:
    return LakeTools(caller=caller, semantic=semantic, policy=policy, path=path, **kwargs)


def test_list_tables_shows_only_granted_tables(
    semantic: SemanticLayer, policy: Policy, path: GovernedQueryPath
) -> None:
    west = {t["name"] for t in _tools(WEST, semantic, policy, path).list_tables()["tables"]}
    finance = {t["name"] for t in _tools(FINANCE, semantic, policy, path).list_tables()["tables"]}
    assert west == {"branches", "borrowers", "loans", "payments"}
    assert finance == west | {"hardship_plans"}
    assert _tools(Caller("x", ("employees",)), semantic, policy, path).list_tables()["tables"] == []


def test_describe_table_never_names_a_restricted_column(
    semantic: SemanticLayer, policy: Policy, path: GovernedQueryPath
) -> None:
    described = _tools(WEST, semantic, policy, path).describe_table("Borrowers")
    names = [c["name"] for c in described["columns"]]
    assert names == ["borrower_id", "region", "state", "credit_band", "income_band", "customer_since"]
    assert described["restricted_columns"] == 7
    assert described["rows"] == "You see the rows where region = 'West'."
    assert "email" not in json.dumps(described)
    assert "email" in [
        c["name"] for c in _tools(COMPLIANCE, semantic, policy, path).describe_table("borrowers")["columns"]
    ]


def test_describe_table_lists_joins_within_the_callers_tables(
    semantic: SemanticLayer, policy: Policy, path: GovernedQueryPath
) -> None:
    west = _tools(WEST, semantic, policy, path).describe_table("loans")
    finance = _tools(FINANCE, semantic, policy, path).describe_table("loans")
    assert "loans.borrower_id = borrowers.borrower_id" in west["joins"]
    assert "hardship_plans.loan_id = loans.loan_id" not in west["joins"]
    assert "hardship_plans.loan_id = loans.loan_id" in finance["joins"]
    assert west["columns"][7] == {
        "name": "principal_amount",
        "type": "double",
        "description": "Amount funded at origination.",
        "unit": "usd",
    }


def test_tables_and_metrics_outside_the_grant_do_not_exist(
    semantic: SemanticLayer, policy: Policy, path: GovernedQueryPath
) -> None:
    west = _tools(WEST, semantic, policy, path)
    assert west.describe_table("hardship_plans") == {
        "error": "The table hardship_plans is not available to your group."
    }
    assert west.describe_table("vault") == {"error": "The table vault is not available to your group."}
    assert "active_hardship_plans" not in {m["name"] for m in west.list_metrics()["metrics"]}
    assert "error" in west.get_metric("active_hardship_plans")
    assert "active_hardship_plans" in {
        m["name"] for m in _tools(FINANCE, semantic, policy, path).list_metrics()["metrics"]
    }


def test_get_metric_returns_the_definition(semantic: SemanticLayer, policy: Policy, path: GovernedQueryPath) -> None:
    metric = _tools(WEST, semantic, policy, path).get_metric("dq rate")
    assert metric["name"] == "delinquency_rate" and metric["unit"] == "ratio"
    assert metric["filters"] == ["status IN ('current', 'delinquent')"]
    assert "days_past_due >= 30" in metric["expression"] and metric["sql"].startswith("SELECT CAST(COUNT(*) FILTER")
    assert metric["examples"][0]["question"] == "What is the delinquency rate by product?"


def test_run_query_results_are_compact(semantic: SemanticLayer, policy: Policy, path: GovernedQueryPath) -> None:
    tools = _tools(FINANCE, semantic, policy, path, result_rows=10)
    result = tools.run_query("SELECT loan_id, principal_amount FROM loans ORDER BY loan_id")
    assert result["decision"] == "allowed" and result["columns"] == ["loan_id", "principal_amount"]
    assert len(result["rows"]) == 10 and result["row_count"] == 200
    assert result["note"].startswith("Showing 10 rows. The result reached the limit of 200 rows")
    assert "sql" not in result and "scope" not in result
    assert len(tools.queries) == 1 and tools.queries[0].row_count == 200


def test_run_query_reports_scope_and_refusals(semantic: SemanticLayer, policy: Policy, path: GovernedQueryPath) -> None:
    tools = _tools(WEST, semantic, policy, path)
    assert tools.run_query("SELECT COUNT(*) AS n FROM loans")["scope"] == "Rows are limited to: region = 'West'"
    assert tools.run_query("DELETE FROM loans") == {
        "decision": "rejected",
        "rule": "not_a_select",
        "message": "Only SELECT statements are allowed, not DELETE.",
    }


def test_dispatch_by_name(semantic: SemanticLayer, policy: Policy, path: GovernedQueryPath) -> None:
    tools = _tools(WEST, semantic, policy, path)
    assert set(DESCRIPTIONS) == set(TOOL_NAMES)
    assert tools.call("list_tables", {}) == tools.list_tables()
    assert tools.call("describe_table", {"table": "loans"})["name"] == "loans"
    assert tools.call("get_metric", {"name": "originations"})["name"] == "originated_principal"
    assert tools.call("run_query", {"sql": "SELECT 1 AS one"})["rows"] == [[1]]
