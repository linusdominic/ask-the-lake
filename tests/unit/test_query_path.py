"""The governed query path: decide, run, record. Nothing is returned that was not recorded."""

from __future__ import annotations

from typing import Any

import pytest

from ask_the_lake.audit import AuditLog
from ask_the_lake.governance import Policy
from ask_the_lake.identity import Caller
from ask_the_lake.query import ALLOWED, FAILED, REJECTED, GovernedQueryPath

from .conftest import FINANCE, WEST, DuckDBRunner, MemoryS3


def test_allowed_query_is_filtered_and_audited(
    path: GovernedQueryPath, runner: DuckDBRunner, audit_store: MemoryS3
) -> None:
    outcome = path.run(WEST, "SELECT region, COUNT(*) AS n FROM loans GROUP BY region", question="Loans by region?")
    assert outcome.decision == ALLOWED
    assert [row[0] for row in outcome.rows] == ["West"]
    assert outcome.executed_sql == runner.statements[-1]
    assert outcome.data_group == "analysts-west" and outcome.row_filters == {"loans": "region = 'West'"}

    (record,) = audit_store.records()
    assert outcome.audit_key is not None and f"audit-bucket/{outcome.audit_key}" in audit_store.objects
    assert record["subject"] == "maria.west" and record["token_groups"] == ["analysts-west", "employees"]
    assert record["decision"] == "allowed" and record["question"] == "Loans by region?"
    assert record["model_sql"] == "SELECT region, COUNT(*) AS n FROM loans GROUP BY region"
    assert record["executed_sql"] == outcome.executed_sql and record["row_count"] == 1
    assert record["channel"] == "agent" and record["limit"] == 200


def test_rejected_query_never_reaches_the_engine_but_is_audited(
    path: GovernedQueryPath, runner: DuckDBRunner, audit_store: MemoryS3
) -> None:
    outcome = path.run(FINANCE, "SELECT email FROM borrowers", channel="mcp")
    assert outcome.decision == REJECTED and outcome.rule == "column_restricted"
    assert outcome.rows == [] and outcome.executed_sql is None and outcome.query_execution_id is None
    assert runner.statements == []
    (record,) = audit_store.records()
    assert record["decision"] == "rejected" and record["rule"] == "column_restricted"
    assert record["channel"] == "mcp" and record["row_count"] is None and record["executed_sql"] is None


@pytest.mark.parametrize("groups", [("employees",), ("analysts-west", "finance"), ()])
def test_caller_without_exactly_one_data_group_gets_nothing(
    path: GovernedQueryPath, runner: DuckDBRunner, audit_store: MemoryS3, groups: tuple[str, ...]
) -> None:
    outcome = path.run(Caller("someone", groups), "SELECT COUNT(*) FROM branches")
    assert outcome.decision == REJECTED and outcome.rule == "no_data_group"
    assert runner.statements == []
    assert audit_store.records()[0]["data_group"] is None


def test_engine_failure_is_reported_and_audited(policy: Policy, audit_store: MemoryS3) -> None:
    from ask_the_lake.athena import AthenaError

    class Broken:
        def run(self, sql: str, max_rows: int) -> Any:
            raise AthenaError("query failed: bytes scanned limit exceeded", "q-123")

    path = GovernedQueryPath(
        policy=policy, runner_for=lambda caller, group: Broken(), audit=AuditLog(audit_store, "audit-bucket")
    )  # type: ignore[arg-type,return-value]
    outcome = path.run(FINANCE, "SELECT COUNT(*) AS n FROM payments")
    assert outcome.decision == FAILED and outcome.rule == "athena_error" and outcome.query_execution_id == "q-123"
    assert "bytes scanned" in outcome.message and outcome.rows == []
    assert audit_store.records()[0]["decision"] == "failed"


def test_no_audit_record_no_rows(policy: Policy, runner: DuckDBRunner) -> None:
    class Unwritable:
        def put_object(self, **kwargs: Any) -> None:
            raise OSError("access denied")

    path = GovernedQueryPath(
        policy=policy, runner_for=lambda caller, group: runner, audit=AuditLog(Unwritable(), "audit-bucket")
    )  # type: ignore[arg-type,return-value]
    with pytest.raises(OSError, match="access denied"):
        path.run(FINANCE, "SELECT COUNT(*) AS n FROM payments")


def test_runner_is_chosen_for_the_callers_group(policy: Policy, runner: DuckDBRunner, audit_store: MemoryS3) -> None:
    asked: list[tuple[str, str]] = []

    def runner_for(caller: Caller, group: str) -> Any:
        asked.append((caller.subject, group))
        return runner

    path = GovernedQueryPath(policy=policy, runner_for=runner_for, audit=AuditLog(audit_store, "audit-bucket"))
    path.run(WEST, "SELECT COUNT(*) AS n FROM loans")
    assert asked == [("maria.west", "analysts-west")]


def test_result_is_cut_at_the_limit(path: GovernedQueryPath) -> None:
    outcome = path.run(FINANCE, "SELECT payment_id FROM payments ORDER BY payment_id")
    assert outcome.limit == 200 and outcome.row_count == 200 and outcome.notes == ("limit_added",)
