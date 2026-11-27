"""The generated rows in an in-process DuckDB, for tests and for the reference answers.

Two views of the same data:

- ``full_database``: every table with every row and column, in a schema named like the
  Glue database. The guard's rewritten SQL runs against this in unit tests, which is the
  same engine the local stack's Athena uses.
- ``caller_view``: only the rows and columns one group may see, removed in Python before
  DuckDB is given anything. A question's gold SQL runs against this unmodified. The
  result is the expected answer: it does not depend on the guard or on Athena.
"""

from __future__ import annotations

import datetime as dt
import decimal
from typing import Any

import duckdb

from ask_the_lake.governance import CallerAccess
from ask_the_lake.semantic import SemanticLayer
from lake_tools.generate import Dataset, Row, arrow_table

Cell = str | int | float | bool | None


def _create(
    con: duckdb.DuckDBPyConnection, semantic: SemanticLayer, table: str, columns: tuple[str, ...], rows: list[Row]
) -> None:
    con.register("incoming", arrow_table(rows, semantic, table, columns))
    con.execute(f'CREATE TABLE "{table}" AS SELECT * FROM incoming')
    con.unregister("incoming")


def _connect(database: str) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    con.execute(f'CREATE SCHEMA "{database}"')
    con.execute(f'USE "{database}"')
    return con


def full_database(dataset: Dataset, semantic: SemanticLayer, database: str) -> duckdb.DuckDBPyConnection:
    con = _connect(database)
    for table, rows in dataset.tables.items():
        _create(con, semantic, table, semantic.tables[table].column_names, rows)
    return con


def row_matches(row: Row, row_filter: str | None) -> bool:
    """Evaluate a policy row filter on one generated row, without any SQL engine."""
    if row_filter is None:
        return True
    import sqlglot
    from sqlglot import exp

    def evaluate(node: Any) -> bool:
        if isinstance(node, exp.Paren):
            return evaluate(node.this)
        if isinstance(node, exp.And):
            return evaluate(node.left) and evaluate(node.right)
        if isinstance(node, exp.Or):
            return evaluate(node.left) or evaluate(node.right)
        if isinstance(node, exp.EQ):
            return bool(str(row[node.left.name]) == node.right.this)
        if isinstance(node, exp.In):
            return str(row[node.this.name]) in {e.this for e in node.expressions}
        raise ValueError(f"unsupported row filter node {type(node).__name__}")

    return evaluate(sqlglot.parse_one(row_filter, read="trino"))


def caller_view(
    dataset: Dataset, semantic: SemanticLayer, database: str, access: CallerAccess
) -> duckdb.DuckDBPyConnection:
    con = _connect(database)
    for table, grant in access.tables.items():
        rows = [row for row in dataset.tables[table] if row_matches(row, grant.row_filter)]
        _create(con, semantic, table, grant.columns, rows)
    return con


def normalise(value: Any) -> Cell:
    """One cell in the form results are compared in."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, decimal.Decimal):
        return round(float(value), 6)
    if isinstance(value, dt.datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, dt.date):
        return value.isoformat()
    return str(value)


def run(con: duckdb.DuckDBPyConnection, sql: str) -> list[list[Cell]]:
    return [[normalise(v) for v in row] for row in con.execute(sql).fetchall()]
