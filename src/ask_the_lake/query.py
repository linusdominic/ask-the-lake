"""The governed query path. Every statement goes through ``GovernedQueryPath.run``.

The agent's tool, the MCP server and the evaluation all call this one function, so there
is one place where SQL is checked, rewritten, run and recorded:

    caller's groups -> one data group -> guard (reject or rewrite) -> Athena -> audit
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from ask_the_lake.athena import AthenaError, AthenaRunner, Cell
from ask_the_lake.audit import AuditLog, AuditRecord
from ask_the_lake.governance import AccessDenied, Policy
from ask_the_lake.guard import Limits, govern
from ask_the_lake.identity import Caller

ALLOWED, REJECTED, FAILED = "allowed", "rejected", "failed"

# Given the caller and their data group, return the runner that talks to Athena as them.
RunnerFactory = Callable[[Caller, str], AthenaRunner]


@dataclass(frozen=True)
class QueryOutcome:
    decision: str  # allowed | rejected | failed
    rule: str
    message: str
    model_sql: str
    data_group: str | None = None
    executed_sql: str | None = None
    tables: tuple[str, ...] = ()
    row_filters: dict[str, str] = field(default_factory=dict)
    limit: int | None = None
    notes: tuple[str, ...] = ()
    query_execution_id: str | None = None
    columns: tuple[str, ...] = ()
    rows: list[list[Cell]] = field(default_factory=list)
    row_count: int = 0
    truncated: bool = False  # the result reached the row limit, so there may be more rows
    bytes_scanned: int | None = None
    audit_key: str | None = None


class GovernedQueryPath:
    def __init__(
        self, *, policy: Policy, runner_for: RunnerFactory, audit: AuditLog, limits: Limits | None = None
    ) -> None:
        self._policy = policy
        self._runner_for = runner_for
        self._audit = audit
        self._limits = limits or Limits()

    def run(self, caller: Caller, sql: str, *, question: str | None = None, channel: str = "agent") -> QueryOutcome:
        started = time.monotonic()
        outcome = self._decide_and_run(caller, sql)
        audit_key = self._audit.write(
            AuditRecord(
                subject=caller.subject,
                token_groups=caller.groups,
                data_group=outcome.data_group,
                channel=channel,
                question=question,
                model_sql=sql,
                decision=outcome.decision,
                rule=outcome.rule,
                message=outcome.message,
                executed_sql=outcome.executed_sql,
                tables=outcome.tables,
                row_filters=outcome.row_filters,
                limit=outcome.limit,
                query_execution_id=outcome.query_execution_id,
                row_count=outcome.row_count if outcome.decision == ALLOWED else None,
                bytes_scanned=outcome.bytes_scanned,
                duration_ms=int((time.monotonic() - started) * 1000),
            )
        )
        return replace(outcome, audit_key=audit_key)

    def _decide_and_run(self, caller: Caller, sql: str) -> QueryOutcome:
        try:
            access = self._policy.access_for(caller.groups)
        except AccessDenied as denied:
            return QueryOutcome(decision=REJECTED, rule="no_data_group", message=str(denied), model_sql=sql)

        decision = govern(sql, access, self._policy.database, self._limits)
        if not decision.allowed or decision.sql is None or decision.limit is None:
            return QueryOutcome(
                decision=REJECTED, rule=decision.rule, message=decision.message, model_sql=sql, data_group=access.group
            )

        governed = QueryOutcome(
            decision=FAILED,
            rule="athena_error",
            message="",
            model_sql=sql,
            data_group=access.group,
            executed_sql=decision.sql,
            tables=decision.tables,
            row_filters=decision.row_filters,
            limit=decision.limit,
            notes=decision.notes,
        )
        try:
            result = self._runner_for(caller, access.group).run(decision.sql, max_rows=decision.limit)
        except AthenaError as err:
            return replace(governed, message=str(err), query_execution_id=err.query_execution_id)
        return replace(
            governed,
            decision=ALLOWED,
            rule="ok",
            message="allowed",
            query_execution_id=result.query_execution_id,
            columns=result.columns,
            rows=result.rows,
            row_count=len(result.rows),
            truncated=result.truncated or len(result.rows) >= decision.limit,
            bytes_scanned=result.bytes_scanned,
        )
