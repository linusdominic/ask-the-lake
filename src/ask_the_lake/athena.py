"""Run one statement through the Athena API: start, poll, page the results.

The workgroup decides where results go and how many bytes a query may scan. This module
never sets a result location of its own, so an enforced workgroup stays enforced.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

Cell = str | int | float | bool | None

_INTEGER_TYPES = {"tinyint", "smallint", "integer", "int", "bigint"}
_FLOAT_TYPES = {"double", "float", "real", "decimal"}
_TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED"}


class AthenaError(Exception):
    def __init__(self, message: str, query_execution_id: str | None = None) -> None:
        super().__init__(message)
        self.query_execution_id = query_execution_id


@dataclass(frozen=True)
class QueryResult:
    query_execution_id: str
    columns: tuple[str, ...]
    types: tuple[str, ...]
    rows: list[list[Cell]]
    truncated: bool  # more rows existed than max_rows
    bytes_scanned: int
    engine_ms: int


def convert(value: str | None, athena_type: str) -> Cell:
    """An Athena result cell as a Python value. Athena returns every value as a string."""
    kind = athena_type.lower()
    if value is None:
        return None
    if kind in _INTEGER_TYPES:
        return int(value) if value != "" else None
    if kind in _FLOAT_TYPES:
        return float(value) if value != "" else None
    if kind == "boolean":
        return value.lower() == "true" if value != "" else None
    return value


class AthenaRunner:
    def __init__(
        self, client: Any, *, workgroup: str, database: str, timeout_seconds: float = 30.0, poll_seconds: float = 0.1
    ) -> None:
        self._client = client
        self._workgroup = workgroup
        self._database = database
        self._timeout = timeout_seconds
        self._poll = poll_seconds

    def run(self, sql: str, max_rows: int) -> QueryResult:
        started = self._client.start_query_execution(
            QueryString=sql,
            WorkGroup=self._workgroup,
            QueryExecutionContext={"Database": self._database, "Catalog": "AwsDataCatalog"},
        )
        query_id: str = started["QueryExecutionId"]
        execution = self._wait(query_id)
        state = execution["Status"]["State"]
        if state != "SUCCEEDED":
            reason = execution["Status"].get("StateChangeReason", state)
            raise AthenaError(f"query {state.lower()}: {reason}", query_id)

        columns, types, rows, truncated = self._fetch(query_id, max_rows)
        statistics = execution.get("Statistics", {})
        return QueryResult(
            query_execution_id=query_id,
            columns=columns,
            types=types,
            rows=rows,
            truncated=truncated,
            bytes_scanned=int(statistics.get("DataScannedInBytes", 0)),
            engine_ms=int(statistics.get("EngineExecutionTimeInMillis", 0)),
        )

    def _wait(self, query_id: str) -> dict[str, Any]:
        deadline = time.monotonic() + self._timeout
        while True:
            execution: dict[str, Any] = self._client.get_query_execution(QueryExecutionId=query_id)["QueryExecution"]
            if execution["Status"]["State"] in _TERMINAL:
                return execution
            if time.monotonic() >= deadline:
                self._client.stop_query_execution(QueryExecutionId=query_id)
                raise AthenaError(f"query cancelled after {self._timeout:g} seconds", query_id)
            time.sleep(self._poll)

    def _fetch(self, query_id: str, max_rows: int) -> tuple[tuple[str, ...], tuple[str, ...], list[list[Cell]], bool]:
        columns: tuple[str, ...] = ()
        types: tuple[str, ...] = ()
        rows: list[list[Cell]] = []
        token: str | None = None
        first_page = True
        while True:
            kwargs: dict[str, Any] = {"QueryExecutionId": query_id, "MaxResults": 1000}
            if token:
                kwargs["NextToken"] = token
            page = self._client.get_query_results(**kwargs)
            result_set = page["ResultSet"]
            if first_page:
                info = result_set["ResultSetMetadata"]["ColumnInfo"]
                columns = tuple(c["Name"] for c in info)
                types = tuple(c["Type"] for c in info)
            page_rows = result_set["Rows"]
            if first_page and page_rows and [c.get("VarCharValue") for c in page_rows[0]["Data"]] == list(columns):
                page_rows = page_rows[1:]  # a SELECT's first row repeats the column names
            first_page = False
            for row in page_rows:
                if len(rows) >= max_rows:
                    return columns, types, rows, True
                rows.append(
                    [convert(cell.get("VarCharValue"), kind) for cell, kind in zip(row["Data"], types, strict=True)]
                )
            token = page.get("NextToken")
            if not token:
                return columns, types, rows, False
