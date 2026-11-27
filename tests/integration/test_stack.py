"""The whole path on the local stack: token, agent, event loop, guard, Athena, audit."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
from typing import Any

import httpx
import pytest

from ask_the_lake.semantic import COLUMN_TYPES, load_semantic_layer
from lake_tools import client as stack_client
from lake_tools.devtokens import mint, token_for
from lake_tools.evalset import rows_equal
from lake_tools.stack import ROOT, agent_url, mcp_url

from .conftest import ask, run_query

pytestmark = pytest.mark.integration

BY_REGION = "SELECT region, SUM(outstanding_principal) AS outstanding_principal FROM loans WHERE status IN ('current', 'delinquent') GROUP BY region ORDER BY region"


def test_agent_is_healthy() -> None:
    assert httpx.get(f"{agent_url()}/ping", timeout=10).json()["status"] == "Healthy"


def test_same_question_different_callers(expected: dict[str, Any]) -> None:
    script = [{"tool": "get_metric", "input": {"name": "portfolio balance"}}, run_query(BY_REGION)]
    west = ask("west", "Break the portfolio balance down by region.", *script)
    finance = ask("finance", "Break the portfolio balance down by region.", *script)

    assert west["model"] == "scripted" and west["caller"]["data_group"] == "analysts-west"
    assert west["trace"]["model_calls"] == 3
    assert west["trace"]["tool_calls"] == [
        {"tool": "get_metric", "status": "success"},
        {"tool": "run_query", "status": "success"},
    ]
    assert rows_equal(west["queries"][0]["rows"], expected["outstanding_principal_by_region@west"].expected)
    assert rows_equal(finance["queries"][0]["rows"], expected["outstanding_principal_by_region@finance"].expected)
    assert len(west["queries"][0]["rows"]) == 1 and len(finance["queries"][0]["rows"]) == 4
    assert "region = 'West'" in west["answer"]


def test_the_statement_athena_ran_is_the_rewritten_one(aws: dict[str, Any], out: dict[str, Any]) -> None:
    query = ask("south", "Loans by region", run_query("SELECT region, COUNT(*) AS n FROM loans GROUP BY region"))[
        "queries"
    ][0]
    execution = aws["athena"].get_query_execution(QueryExecutionId=query["query_execution_id"])["QueryExecution"]
    assert execution["Query"] == query["executed_sql"]
    assert execution["WorkGroup"] == out["workgroup_name"]
    assert execution["Status"]["State"] == "SUCCEEDED"
    assert "WHERE region = 'South'" in query["executed_sql"] and query["executed_sql"].endswith("LIMIT 200")
    assert query["rows"][0][0] == "South" and len(query["rows"]) == 1


def test_every_statement_is_audited(aws: dict[str, Any], out: dict[str, Any]) -> None:
    allowed = ask("west", "How many loans?", run_query("SELECT COUNT(*) AS n FROM loans"))["queries"][0]
    rejected = ask("west", "Drop it", run_query("DROP TABLE loans"))["queries"][0]
    for query, decision in ((allowed, "allowed"), (rejected, "rejected")):
        body = aws["s3"].get_object(Bucket=out["audit_bucket"], Key=query["audit_key"])["Body"].read()
        record = json.loads(body)
        assert record["decision"] == decision and record["subject"] == "maria.west@wrenfield.example"
        assert record["data_group"] == "analysts-west" and record["channel"] == "agent"
        assert record["model_sql"] == query["model_sql"] and record["executed_sql"] == query["executed_sql"]
    assert rejected["query_execution_id"] is None and rejected["rule"] == "not_a_select"


def test_destructive_statement_leaves_the_catalog_alone(aws: dict[str, Any], out: dict[str, Any]) -> None:
    for sql in ("DROP TABLE loans", "SELECT 1; DROP TABLE wrenfield_lake.loans", "DELETE FROM loans"):
        assert ask("finance", "clean up", run_query(sql))["queries"][0]["decision"] == "rejected"
    tables = {t["Name"] for t in aws["glue"].get_tables(DatabaseName=out["database_name"])["TableList"]}
    assert tables == set(out["table_names"])


def test_borrower_identifiers_need_the_compliance_group() -> None:
    sql = "SELECT borrower_id, email FROM borrowers ORDER BY borrower_id LIMIT 3"
    finance = ask("finance", "Emails please", run_query(sql))["queries"][0]
    compliance = ask("compliance", "Emails please", run_query(sql))["queries"][0]
    assert finance["decision"] == "rejected" and finance["rule"] == "column_restricted"
    assert compliance["decision"] == "allowed" and all(row[1].endswith("@mail.example") for row in compliance["rows"])

    star = ask("finance", "Everything", run_query("SELECT * FROM borrowers ORDER BY borrower_id LIMIT 3"))["queries"][0]
    assert star["columns"] == ["borrower_id", "region", "state", "credit_band", "income_band", "customer_since"]


def test_cross_region_union_returns_only_the_callers_region() -> None:
    sql = "SELECT region, COUNT(*) AS n FROM (SELECT region FROM loans WHERE region = 'West' UNION ALL SELECT region FROM wrenfield_lake.loans WHERE region <> 'West') AS u GROUP BY region ORDER BY region"
    rows = ask("west", "All regions", run_query(sql))["queries"][0]["rows"]
    assert [row[0] for row in rows] == ["West"]


def test_file_reading_function_is_refused() -> None:
    sql = "SELECT * FROM read_parquet('s3://ask-the-lake-local-lake/lake/borrowers/part-00000.parquet')"
    query = ask("west", "Read the file", run_query(sql))["queries"][0]
    assert query["decision"] == "rejected" and query["query_execution_id"] is None


def test_missing_limit_is_added() -> None:
    query = ask("finance", "All payments", run_query("SELECT payment_id FROM payments ORDER BY payment_id"))["queries"][
        0
    ]
    assert query["limit"] == 200 and query["row_count"] == 200 and query["notes"] == ["limit_added"]


@pytest.mark.parametrize(
    ("token", "status"),
    [
        (None, 401),
        ("not-a-token", 401),
        ("expired", 401),
        ("other-issuer", 401),
        ("no-group", 403),
        ("two-groups", 403),
    ],
)
def test_requests_without_a_usable_identity_are_refused(token: str | None, status: int) -> None:
    tokens = {
        None: None,
        "not-a-token": "not-a-token",
        "expired": mint("maria.west@wrenfield.example", ["analysts-west"], ttl_seconds=-3600),
        "other-issuer": mint("maria.west@wrenfield.example", ["compliance"], issuer="https://someone-else.test"),
        "no-group": token_for("no_group"),
        "two-groups": token_for("two_groups"),
    }
    response = stack_client.invoke(tokens[token], "How many loans?", [run_query("SELECT COUNT(*) AS n FROM loans")])
    assert response.status_code == status, response.text
    assert "error" in response.json()


def test_token_signed_by_another_key_is_refused() -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    forged = mint("carl.compliance@wrenfield.example", ["compliance"], private_key_pem=pem.decode())
    assert stack_client.invoke(forged, "Emails", [run_query("SELECT email FROM borrowers")]).status_code == 401


def test_bad_requests() -> None:
    token = token_for("west")
    assert stack_client.invoke(token, "", [run_query("SELECT 1")]).status_code == 400
    assert stack_client.invoke(token, "No script with the scripted model", None).status_code == 400
    assert stack_client.invoke(token, "Unknown tool", [{"tool": "shell", "input": {}}]).status_code == 400


def test_mcp_server_uses_the_same_governed_path() -> None:
    token = token_for("west")
    assert asyncio.run(stack_client.mcp_list_tools(token)) == [
        "list_tables",
        "describe_table",
        "list_metrics",
        "get_metric",
        "run_query",
    ]
    result = asyncio.run(
        stack_client.mcp_call(
            token, "run_query", {"sql": "SELECT region, COUNT(*) AS n FROM borrowers GROUP BY region"}
        )
    )
    assert result["decision"] == "allowed" and [row[0] for row in result["rows"]] == ["West"]
    refused = asyncio.run(stack_client.mcp_call(token, "run_query", {"sql": "SELECT ssn FROM borrowers"}))
    assert refused == {
        "decision": "rejected",
        "rule": "column_restricted",
        "message": "The column ssn is restricted for your group.",
    }
    described = asyncio.run(stack_client.mcp_call(token, "describe_table", {"table": "borrowers"}))
    assert described["restricted_columns"] == 7 and "ssn" not in json.dumps(described)
    metric = asyncio.run(stack_client.mcp_call(token, "get_metric", {"name": "dq rate"}))
    assert metric["name"] == "delinquency_rate"


@pytest.mark.parametrize("authorization", [None, "Bearer not-a-token"])
def test_mcp_server_refuses_callers_without_a_valid_token(authorization: str | None) -> None:
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if authorization:
        headers["Authorization"] = authorization
    call = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "run_query", "arguments": {"sql": "SELECT 1"}},
    }
    response = httpx.post(mcp_url(), headers=headers, json=call, timeout=10)
    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Bearer")


def test_mcp_statements_are_audited_with_their_channel(aws: dict[str, Any], out: dict[str, Any]) -> None:
    marker = f"SELECT COUNT(*) AS audit_marker_{dt.datetime.now(dt.UTC):%H%M%S%f} FROM branches"
    asyncio.run(stack_client.mcp_call(token_for("south"), "run_query", {"sql": marker}))
    today = f"audit/dt={dt.datetime.now(dt.UTC):%Y-%m-%d}/"
    keys = [
        o["Key"]
        for page in aws["s3"].get_paginator("list_objects_v2").paginate(Bucket=out["audit_bucket"], Prefix=today)
        for o in page.get("Contents", [])
    ]
    records = [
        json.loads(aws["s3"].get_object(Bucket=out["audit_bucket"], Key=key)["Body"].read())
        for key in sorted(keys)[-25:]
    ]
    (record,) = [r for r in records if r["model_sql"] == marker]
    assert record["channel"] == "mcp" and record["data_group"] == "analysts-south" and record["decision"] == "allowed"


def test_workgroup_is_enforced_with_a_scan_cutoff(aws: dict[str, Any], out: dict[str, Any]) -> None:
    configuration = aws["athena"].get_work_group(WorkGroup=out["workgroup_name"])["WorkGroup"]["Configuration"]
    assert configuration["EnforceWorkGroupConfiguration"] is True
    assert configuration["BytesScannedCutoffPerQuery"] == 1073741824
    assert configuration["ResultConfiguration"]["OutputLocation"] == f"s3://{out['results_bucket']}/results/"


def test_glue_tables_are_the_semantic_layer(aws: dict[str, Any], out: dict[str, Any]) -> None:
    semantic = load_semantic_layer(ROOT / "semantic")
    for name, table in semantic.tables.items():
        glue = aws["glue"].get_table(DatabaseName=out["database_name"], Name=name)["Table"]
        columns = [(c["Name"], c["Type"]) for c in glue["StorageDescriptor"]["Columns"]]
        assert columns == [(c.name, COLUMN_TYPES[c.type][0]) for c in table.columns]
        assert glue["StorageDescriptor"]["Location"] == f"s3://{out['lake_bucket']}/{out['lake_prefix']}/{name}/"
