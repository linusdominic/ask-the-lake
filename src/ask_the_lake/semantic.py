"""The semantic layer: what the tables, columns and metrics mean.

One YAML file per subject area under ``semantic/``. The files are the catalog: the Glue
tables, the generated Parquet, the guard's column resolution and the agent's tools all
read the same column lists, so the model is never told about a column that is not there.

Loading validates the files against themselves: every metric expression, filter and
dimension must use columns of its table, every join must name real columns, and every
example must parse as a single SELECT.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sqlglot
import yaml
from sqlglot import exp
from sqlglot.errors import SqlglotError

DIALECT = "trino"

# Semantic type -> (Glue/Athena type, DuckDB type). The three spellings of one type.
COLUMN_TYPES: dict[str, tuple[str, str]] = {
    "string": ("string", "VARCHAR"),
    "int": ("int", "INTEGER"),
    "double": ("double", "DOUBLE"),
    "date": ("date", "DATE"),
}

RELATIONSHIPS = {"many_to_one", "one_to_one"}
UNITS = {"usd", "count", "ratio", "percent", "months", "days"}


class SemanticError(ValueError):
    """The semantic files are inconsistent. Raised at load time, never per request."""


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    description: str
    unit: str | None = None


@dataclass(frozen=True)
class Table:
    name: str
    subject_area: str
    description: str
    grain: str
    primary_key: str
    columns: tuple[Column, ...]
    synonyms: tuple[str, ...] = ()

    @property
    def column_names(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.columns)

    def column(self, name: str) -> Column:
        for c in self.columns:
            if c.name == name:
                return c
        raise KeyError(name)


@dataclass(frozen=True)
class Join:
    left_table: str
    left_column: str
    right_table: str
    right_column: str
    relationship: str
    description: str

    @property
    def condition(self) -> str:
        return f"{self.left_table}.{self.left_column} = {self.right_table}.{self.right_column}"


@dataclass(frozen=True)
class Metric:
    name: str
    label: str
    table: str
    unit: str
    description: str
    expression: str
    filters: tuple[str, ...] = ()
    time_column: str | None = None
    dimensions: tuple[str, ...] = ()
    synonyms: tuple[str, ...] = ()

    def sql(self) -> str:
        """The metric as a statement at its coarsest grain: one row for the whole table."""
        where = f" WHERE {' AND '.join(self.filters)}" if self.filters else ""
        return f"SELECT {self.expression} AS {self.name} FROM {self.table}{where}"  # noqa: S608 - validated at load


@dataclass(frozen=True)
class Example:
    question: str
    sql: str
    metric: str | None = None


@dataclass(frozen=True)
class SemanticLayer:
    tables: dict[str, Table]
    metrics: dict[str, Metric]
    joins: tuple[Join, ...]
    examples: tuple[Example, ...]
    subject_areas: dict[str, str] = field(default_factory=dict)

    def find_metric(self, name: str) -> Metric | None:
        """Look a metric up by its name, its label or any of its synonyms."""
        key = _key(name)
        for metric in self.metrics.values():
            if key in {_key(metric.name), _key(metric.label), *(_key(s) for s in metric.synonyms)}:
                return metric
        return None

    def joins_for(self, table: str) -> tuple[Join, ...]:
        return tuple(j for j in self.joins if table in (j.left_table, j.right_table))

    def examples_for(self, metric: str) -> tuple[Example, ...]:
        return tuple(e for e in self.examples if e.metric == metric)


def _key(text: str) -> str:
    return " ".join(text.lower().replace("_", " ").replace("-", " ").split())


def load_semantic_layer(directory: Path) -> SemanticLayer:
    files = sorted(directory.glob("*.yaml"))
    if not files:
        raise SemanticError(f"no semantic files in {directory}")

    tables: dict[str, Table] = {}
    metrics: dict[str, Metric] = {}
    joins: list[Join] = []
    examples: list[Example] = []
    areas: dict[str, str] = {}
    raw_joins: list[dict[str, Any]] = []
    raw_metrics: list[dict[str, Any]] = []

    for path in files:
        doc = yaml.safe_load(path.read_text())
        if not isinstance(doc, dict):
            raise SemanticError(f"{path.name}: expected a mapping at the top level")
        area = _require(doc, "subject_area", path.name)
        areas[area] = _require(doc, "description", path.name)
        for raw in doc.get("tables", []):
            table = _table(raw, area, path.name)
            if table.name in tables:
                raise SemanticError(f"{path.name}: table {table.name} is defined twice")
            tables[table.name] = table
        raw_joins.extend(doc.get("joins", []))
        raw_metrics.extend(doc.get("metrics", []))
        for raw in doc.get("examples", []):
            examples.append(
                Example(question=_require(raw, "question", path.name), sql=raw["sql"].strip(), metric=raw.get("metric"))
            )

    for raw in raw_joins:
        joins.append(_join(raw, tables))
    for raw in raw_metrics:
        metric = _metric(raw, tables)
        if metric.name in metrics:
            raise SemanticError(f"metric {metric.name} is defined twice")
        metrics[metric.name] = metric

    layer = SemanticLayer(
        tables=tables, metrics=metrics, joins=tuple(joins), examples=tuple(examples), subject_areas=areas
    )
    _check_synonyms(layer)
    _check_examples(layer)
    return layer


def _require(raw: dict[str, Any], key: str, where: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise SemanticError(f"{where}: missing '{key}'")
    return value.strip()


def _table(raw: dict[str, Any], area: str, where: str) -> Table:
    name = _require(raw, "name", where)
    columns: list[Column] = []
    for col in raw.get("columns", []):
        col_name = _require(col, "name", f"{where}: {name}")
        col_type = _require(col, "type", f"{where}: {name}.{col_name}")
        if col_type not in COLUMN_TYPES:
            raise SemanticError(f"{name}.{col_name}: unknown type '{col_type}'")
        unit = col.get("unit")
        if unit is not None and unit not in UNITS:
            raise SemanticError(f"{name}.{col_name}: unknown unit '{unit}'")
        columns.append(
            Column(
                name=col_name, type=col_type, description=_require(col, "description", f"{name}.{col_name}"), unit=unit
            )
        )
    names = [c.name for c in columns]
    if not names:
        raise SemanticError(f"{name}: a table needs columns")
    if len(set(names)) != len(names):
        raise SemanticError(f"{name}: duplicate column")
    if any(n != n.lower() for n in [name, *names]):
        raise SemanticError(f"{name}: table and column names are lower case, as Athena stores them")
    primary_key = _require(raw, "primary_key", name)
    if primary_key not in names:
        raise SemanticError(f"{name}: primary_key {primary_key} is not a column")
    return Table(
        name=name,
        subject_area=area,
        description=_require(raw, "description", name),
        grain=_require(raw, "grain", name),
        primary_key=primary_key,
        columns=tuple(columns),
        synonyms=tuple(raw.get("synonyms", [])),
    )


def _join(raw: dict[str, Any], tables: dict[str, Table]) -> Join:
    sides = []
    for side in ("left", "right"):
        ref = _require(raw, side, "join")
        table, _, column = ref.partition(".")
        if table not in tables or column not in tables[table].column_names:
            raise SemanticError(f"join: {ref} is not a known table.column")
        sides.append((table, column))
    relationship = _require(raw, "relationship", "join")
    if relationship not in RELATIONSHIPS:
        raise SemanticError(f"join {sides}: unknown relationship '{relationship}'")
    return Join(sides[0][0], sides[0][1], sides[1][0], sides[1][1], relationship, _require(raw, "description", "join"))


def expression_columns(sql: str) -> set[str]:
    """Column names used in a SQL expression. Raises SemanticError if it does not parse."""
    try:
        tree = sqlglot.parse_one(sql, read=DIALECT)
    except SqlglotError as err:
        raise SemanticError(f"cannot parse expression: {sql!r}: {err}") from err
    if tree.find(exp.Select, exp.Subquery):
        raise SemanticError(f"expressions cannot contain a subquery: {sql!r}")
    return {c.name.lower() for c in tree.find_all(exp.Column)}


def _metric(raw: dict[str, Any], tables: dict[str, Table]) -> Metric:
    name = _require(raw, "name", "metric")
    table_name = _require(raw, "table", name)
    if table_name not in tables:
        raise SemanticError(f"metric {name}: unknown table {table_name}")
    known = set(tables[table_name].column_names)
    unit = _require(raw, "unit", name)
    if unit not in UNITS:
        raise SemanticError(f"metric {name}: unknown unit '{unit}'")
    expression = _require(raw, "expression", name)
    filters = tuple(str(f).strip() for f in raw.get("filters", []))
    dimensions = tuple(raw.get("dimensions", []))
    time_column = raw.get("time_column")

    used: set[str] = expression_columns(expression)
    for f in filters:
        used |= expression_columns(f)
    used |= set(dimensions)
    if time_column is not None:
        if time_column not in known or tables[table_name].column(time_column).type != "date":
            raise SemanticError(f"metric {name}: time_column {time_column} must be a date column of {table_name}")
        used.add(time_column)
    unknown = sorted(used - known)
    if unknown:
        raise SemanticError(f"metric {name}: {', '.join(unknown)} not in {table_name}")
    if not exp.maybe_parse(expression, dialect=DIALECT).find(exp.AggFunc):
        raise SemanticError(f"metric {name}: the expression must be an aggregate")

    return Metric(
        name=name,
        label=_require(raw, "label", name),
        table=table_name,
        unit=unit,
        description=" ".join(_require(raw, "description", name).split()),
        expression=expression,
        filters=filters,
        time_column=time_column,
        dimensions=dimensions,
        synonyms=tuple(raw.get("synonyms", [])),
    )


def _check_synonyms(layer: SemanticLayer) -> None:
    """A synonym that points at two metrics would make get_metric ambiguous."""
    seen: dict[str, str] = {}
    for metric in layer.metrics.values():
        for term in {_key(metric.name), _key(metric.label), *(_key(s) for s in metric.synonyms)}:
            if term in seen and seen[term] != metric.name:
                raise SemanticError(f"'{term}' names both {seen[term]} and {metric.name}")
            seen[term] = metric.name


def _check_examples(layer: SemanticLayer) -> None:
    for example in layer.examples:
        try:
            statements = [s for s in sqlglot.parse(example.sql, read=DIALECT) if s is not None]
        except SqlglotError as err:
            raise SemanticError(f"example {example.question!r} does not parse: {err}") from err
        if len(statements) != 1 or not isinstance(statements[0], exp.Select):
            raise SemanticError(f"example {example.question!r} must be one SELECT")
        for table in statements[0].find_all(exp.Table):
            if table.name not in layer.tables:
                raise SemanticError(f"example {example.question!r} uses unknown table {table.name}")
        if example.metric is not None and example.metric not in layer.metrics:
            raise SemanticError(f"example {example.question!r} names unknown metric {example.metric}")
