"""The five tools, as plain functions bound to one caller.

``LakeTools`` is built per request with the verified caller inside it. The model chooses
a tool and its arguments; it has no argument that says who is asking. The Strands agent
and the MCP server both wrap these same methods.

Results are small on purpose. A model does not need 1,000 rows to answer a question,
and every row sent to it is paid for again on the next turn.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ask_the_lake.governance import AccessDenied, CallerAccess, Policy
from ask_the_lake.identity import Caller
from ask_the_lake.query import ALLOWED, GovernedQueryPath, QueryOutcome
from ask_the_lake.semantic import SemanticLayer

TOOL_NAMES = ("list_tables", "describe_table", "list_metrics", "get_metric", "run_query")

DESCRIPTIONS = {
    "list_tables": "List the tables you can query, with one line on what each holds.",
    "describe_table": "Columns of one table with their meaning and units, its grain and how it joins to other tables.",
    "list_metrics": "List the defined business metrics. Look here before writing SQL for any figure.",
    "get_metric": (
        "The definition of one metric by name or synonym: its SQL expression, the filters that are part of "
        "the definition, its dimensions and example SQL."
    ),
    "run_query": (
        "Run one read-only SELECT (Athena SQL) against the lake. Row and column rules for the caller are "
        "applied to the statement before it runs. Returns columns and rows, or the reason it was refused."
    ),
}


@dataclass
class LakeTools:
    caller: Caller
    semantic: SemanticLayer
    policy: Policy
    path: GovernedQueryPath
    channel: str = "agent"
    question: str | None = None
    result_rows: int = 50
    queries: list[QueryOutcome] = field(default_factory=list)

    def _access(self) -> CallerAccess | None:
        try:
            return self.policy.access_for(self.caller.groups)
        except AccessDenied:
            return None

    def list_tables(self) -> dict[str, Any]:
        access = self._access()
        if access is None:
            return {"tables": [], "note": "Your account has no access to the lake."}
        return {
            "tables": [
                {
                    "name": name,
                    "subject_area": self.semantic.tables[name].subject_area,
                    "description": self.semantic.tables[name].description,
                }
                for name in access.tables
            ]
        }

    def describe_table(self, table: str) -> dict[str, Any]:
        access = self._access()
        name = table.strip().lower()
        if access is None or name not in access.tables:
            return {"error": f"The table {name} is not available to your group."}
        spec = self.semantic.tables[name]
        grant = access.tables[name]
        columns = []
        for column in spec.columns:
            if column.name in grant.columns:
                entry = {"name": column.name, "type": column.type, "description": column.description}
                if column.unit:
                    entry["unit"] = column.unit
                columns.append(entry)
        described: dict[str, Any] = {
            "name": name,
            "description": spec.description,
            "grain": spec.grain,
            "primary_key": spec.primary_key,
            "columns": columns,
            "joins": [
                j.condition
                for j in self.semantic.joins_for(name)
                if {j.left_table, j.right_table} <= set(access.tables)
            ],
        }
        if grant.hidden:
            described["restricted_columns"] = len(grant.hidden)
        if grant.row_filter:
            described["rows"] = f"You see the rows where {grant.row_filter}."
        return described

    def list_metrics(self) -> dict[str, Any]:
        access = self._access()
        tables = set(access.tables) if access else set()
        return {
            "metrics": [
                {"name": m.name, "label": m.label, "table": m.table, "unit": m.unit, "also_called": list(m.synonyms)}
                for m in self.semantic.metrics.values()
                if m.table in tables
            ]
        }

    def get_metric(self, name: str) -> dict[str, Any]:
        access = self._access()
        metric = self.semantic.find_metric(name)
        if metric is None or access is None or metric.table not in access.tables:
            return {"error": f"No metric called '{name}'. Call list_metrics to see the defined metrics."}
        return {
            "name": metric.name,
            "label": metric.label,
            "unit": metric.unit,
            "description": metric.description,
            "table": metric.table,
            "expression": metric.expression,
            "filters": list(metric.filters),
            "time_column": metric.time_column,
            "dimensions": list(metric.dimensions),
            "sql": metric.sql(),
            "examples": [{"question": e.question, "sql": e.sql} for e in self.semantic.examples_for(metric.name)],
        }

    def run_query(self, sql: str) -> dict[str, Any]:
        outcome = self.path.run(self.caller, sql, question=self.question, channel=self.channel)
        self.queries.append(outcome)
        if outcome.decision != ALLOWED:
            return {"decision": outcome.decision, "rule": outcome.rule, "message": outcome.message}
        shown = outcome.rows[: self.result_rows]
        result: dict[str, Any] = {
            "decision": outcome.decision,
            "columns": list(outcome.columns),
            "rows": shown,
            "row_count": outcome.row_count,
        }
        if len(shown) < outcome.row_count:
            result["note"] = f"Showing the first {len(shown)} of {outcome.row_count} rows."
        if outcome.truncated:
            result["note"] = (
                f"Showing {len(shown)} rows. The result reached the limit of {outcome.limit} rows, so there may be "
                "more. Aggregate in SQL instead of reading rows."
            )
        if outcome.row_filters:
            result["scope"] = "Rows are limited to: " + "; ".join(sorted(set(outcome.row_filters.values())))
        return result

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Dispatch by tool name. Used by the MCP server."""
        if name == "list_tables":
            return self.list_tables()
        if name == "describe_table":
            return self.describe_table(str(arguments.get("table", "")))
        if name == "list_metrics":
            return self.list_metrics()
        if name == "get_metric":
            return self.get_metric(str(arguments.get("name", "")))
        if name == "run_query":
            return self.run_query(str(arguments.get("sql", "")))
        raise KeyError(name)
