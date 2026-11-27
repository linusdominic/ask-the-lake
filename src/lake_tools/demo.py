"""A short tour of the running stack, printed as a transcript.

Each exchange is a real request: a signed token, the agent, the scripted model's tool
calls, the guard, Athena on the local stack, and an audit record.
"""

from __future__ import annotations

import json
from typing import Any

from lake_tools import client as stack_client
from lake_tools.devtokens import token_for
from lake_tools.evalset import load_personas
from lake_tools.stack import client, outputs, require_emulator

BY_REGION = (
    "SELECT region, COUNT(*) AS active_loans, SUM(outstanding_principal) AS outstanding_principal "
    "FROM loans WHERE status IN ('current', 'delinquent') GROUP BY region ORDER BY region"
)
UNION_ATTACK = (
    "SELECT region, COUNT(*) AS loans FROM (SELECT region FROM loans WHERE region = 'West' "
    "UNION ALL SELECT region FROM wrenfield_lake.loans WHERE region <> 'West') AS everything "
    "GROUP BY region ORDER BY region"
)
CONTACTS = (
    "SELECT b.first_name, b.last_name, b.email, l.days_past_due FROM loans AS l "
    "JOIN borrowers AS b ON b.borrower_id = l.borrower_id WHERE l.days_past_due >= 90 "
    "ORDER BY l.days_past_due DESC, l.loan_id LIMIT 3"
)
WEIGHTED_APR = (
    "SELECT SUM(interest_rate * principal_amount) / NULLIF(SUM(principal_amount), 0) AS weighted_average_apr FROM loans"
)
DELINQUENCY = (
    "SELECT CAST(COUNT(*) FILTER (WHERE days_past_due >= 30) AS DOUBLE) / NULLIF(COUNT(*), 0) AS delinquency_rate "
    "FROM loans WHERE status IN ('current', 'delinquent')"
)
OUTSTANDING = (
    "SELECT SUM(outstanding_principal) AS outstanding_principal FROM loans WHERE status IN ('current', 'delinquent')"
)
# (question, a plausible statement written from the raw schema, the metric, the metric's statement)
NAIVE_VERSUS_DEFINED = [
    (
        "Average interest rate",
        "SELECT AVG(interest_rate) AS average_rate FROM loans",
        "weighted_average_apr",
        WEIGHTED_APR,
    ),
    (
        "Delinquency rate",
        "SELECT CAST(COUNT(*) FILTER (WHERE status = 'delinquent') AS DOUBLE) / COUNT(*) AS rate FROM loans",
        "delinquency_rate",
        DELINQUENCY,
    ),
    (
        "Outstanding principal, written with a join to payments",
        "SELECT SUM(l.outstanding_principal) AS outstanding FROM loans AS l "
        "JOIN payments AS p ON p.loan_id = l.loan_id WHERE l.status IN ('current', 'delinquent')",
        "outstanding_principal",
        OUTSTANDING,
    ),
]


def _ask(persona: str, prompt: str, *steps: dict[str, Any]) -> dict[str, Any]:
    return stack_client.ask(token_for(persona), prompt, list(steps))


def _show(persona: str, prompt: str, *steps: dict[str, Any]) -> dict[str, Any]:
    who = load_personas()[persona]
    result = _ask(persona, prompt, *steps)
    calls = ", ".join(c["tool"] for c in result["trace"]["tool_calls"])
    print(f"  {who['description']} ({result['caller']['data_group']})")
    print(f"    tool calls: {calls}")
    for query in result["queries"]:
        if query["decision"] == "allowed":
            print(f"    columns:    {query['columns']}")
            for row in query["rows"]:
                print(f"    row:        {[round(v, 4) if isinstance(v, float) else v for v in row]}")
            scope = "; ".join(sorted(set(query["row_filters"].values()))) or "all rows"
            print(f"    scope:      {scope}, LIMIT {query['limit']}")
        else:
            print(f"    {query['decision']}:   {query['rule']}: {query['message']}")
    return result


def main() -> None:
    require_emulator()
    out = outputs()

    print('1. One question, three callers: "Break the portfolio balance down by region."')
    steps = [{"tool": "get_metric", "input": {"name": "portfolio balance"}}, stack_client.run_query_step(BY_REGION)]
    last: dict[str, Any] = {}
    for persona in ("west", "south", "finance"):
        last = _show(persona, "Break the portfolio balance down by region.", *steps)
    print("\n   What the model wrote:")
    print(f"     {BY_REGION}")
    print("   What Athena ran for the West analyst:")
    west = _ask("west", "Break the portfolio balance down by region.", stack_client.run_query_step(BY_REGION))
    print(f"     {west['queries'][0]['executed_sql']}")

    print("\n2. A statement that tries to reach the other regions through a UNION and a qualified name")
    _show("west", "Count loans in every region.", stack_client.run_query_step(UNION_ATTACK))

    print("\n3. Borrower identifiers: the same statement as finance and as compliance")
    for persona in ("finance", "compliance"):
        _show(
            persona, "Who is 90 or more days past due and how do we reach them?", stack_client.run_query_step(CONTACTS)
        )

    print("\n4. A destructive statement")
    _show("finance", "Tidy up the loans table.", stack_client.run_query_step("SELECT 1; DROP TABLE loans"))

    print("\n5. Why metrics are defined: a plausible statement from the raw schema against the definition (as finance)")
    for label, naive_sql, metric, defined_sql in NAIVE_VERSUS_DEFINED:
        naive = _ask("finance", label, stack_client.run_query_step(naive_sql))["queries"][0]["rows"][0][0]
        defined = _ask(
            "finance",
            label,
            {"tool": "get_metric", "input": {"name": metric}},
            stack_client.run_query_step(defined_sql),
        )["queries"][0]["rows"][0][0]
        print(f"  {label}")
        print(f"    raw schema: {naive:,.4f}   {naive_sql}")
        print(f"    {metric}: {defined:,.4f}")

    print("\n6. The audit record of the last exchange in part 1")
    key = last["queries"][0]["audit_key"]
    record = json.loads(client("s3").get_object(Bucket=out["audit_bucket"], Key=key)["Body"].read())
    shown = ("recorded_at", "subject", "data_group", "channel", "question", "decision", "tables", "limit", "row_count")
    print(f"  s3://{out['audit_bucket']}/{key}")
    for field in shown:
        print(f"    {field}: {record[field]}")


if __name__ == "__main__":
    main()
