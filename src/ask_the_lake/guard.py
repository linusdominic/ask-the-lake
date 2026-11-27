"""The SQL guard: decide whether a statement may run, and rewrite it so it can only see
what the caller may see.

The guard is a pure function. It takes the model's SQL and the caller's access and
returns a decision. It never touches Athena, so it is tested in-process on DuckDB.

How it works, in order:

1. Parse with sqlglot (Trino dialect). Exactly one statement, and its root is a SELECT
   or a set operation of SELECTs.
2. Every node of the syntax tree must be on an allow-list. A construct the guard has
   never heard of is refused, so the guard fails closed when the parser learns new syntax.
3. Every table reference is resolved with scope analysis: it is either a CTE of this
   statement or a table the caller's group is granted. Nothing else gets through.
4. Each granted table reference is replaced by a subquery that selects only the
   caller's visible columns and applies the caller's row filter. A UNION, self-join,
   CTE or subquery that names the table again gets the same subquery again.
5. Every column in the rewritten statement must resolve. A restricted column cannot,
   because no subquery exposes it.
6. A LIMIT is added or lowered to the cap.
7. The SQL that runs is generated from the tree, never copied from the model's text,
   so comments and anything the parser did not understand cannot reach the engine. The
   generated SQL is parsed once more and its table references are checked again.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import OptimizeError, SqlglotError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, traverse_scope

from ask_the_lake.governance import CallerAccess

DIALECT = "trino"
CATALOG = "awsdatacatalog"

# sqlglot logs a warning when it falls back to an opaque Command node. Those statements
# are rejected below; the warning is noise.
logging.getLogger("sqlglot").setLevel(logging.ERROR)


@dataclass(frozen=True)
class Limits:
    default_limit: int = 200  # LIMIT added when the statement has none
    max_limit: int = 1000  # a larger LIMIT is lowered to this
    max_sql_chars: int = 8000
    max_table_references: int = 8
    max_joins: int = 5


@dataclass(frozen=True)
class Decision:
    allowed: bool
    rule: str  # "ok", or the name of the rule that rejected the statement
    message: str
    sql: str | None = None  # the statement to run; None when rejected
    tables: tuple[str, ...] = ()  # granted tables the statement reads
    row_filters: dict[str, str] = field(default_factory=dict)  # table -> filter applied
    limit: int | None = None
    notes: tuple[str, ...] = ()  # e.g. "limit_added", "limit_lowered"


class _Reject(Exception):
    def __init__(self, rule: str, message: str) -> None:
        super().__init__(message)
        self.rule = rule
        self.message = message


# --- the allow-list -----------------------------------------------------------------

_STRUCTURE: tuple[type[exp.Expression], ...] = (
    exp.Select,
    exp.Union,
    exp.Intersect,
    exp.Except,
    exp.Subquery,
    exp.With,
    exp.CTE,
    exp.From,
    exp.Join,
    exp.Table,
    exp.TableAlias,
    exp.Where,
    exp.Group,
    exp.Having,
    exp.Order,
    exp.Ordered,
    exp.Limit,
    exp.Distinct,
    exp.Alias,
    exp.Column,
    exp.Identifier,
    exp.Star,
    exp.Literal,
    exp.Boolean,
    exp.Null,
    exp.Var,
    exp.DataType,
    exp.DataTypeParam,
    exp.Paren,
    exp.Window,
    exp.WindowSpec,
    exp.Filter,
)

_OPERATORS: tuple[type[exp.Expression], ...] = (
    exp.And,
    exp.Or,
    exp.Not,
    exp.EQ,
    exp.NEQ,
    exp.GT,
    exp.GTE,
    exp.LT,
    exp.LTE,
    exp.Is,
    exp.In,
    exp.Between,
    exp.Like,
    exp.Exists,
    exp.Add,
    exp.Sub,
    exp.Mul,
    exp.Div,
    exp.Mod,
    exp.Neg,
    exp.DPipe,
)

# Functions that mean the same in Athena (Trino) and in DuckDB. No function here reads a
# file, a URL, an environment variable or engine metadata.
_FUNCTIONS: tuple[type[exp.Expression], ...] = (
    exp.Count,
    exp.Sum,
    exp.Avg,
    exp.Min,
    exp.Max,
    exp.Coalesce,
    exp.Nullif,
    exp.Case,
    exp.If,
    exp.Cast,
    exp.Round,
    exp.Abs,
    exp.Floor,
    exp.Ceil,
    exp.Greatest,
    exp.Least,
    exp.Lower,
    exp.Upper,
    exp.Trim,
    exp.Length,
    exp.Substring,
    exp.Concat,
    exp.DateTrunc,
    exp.TimestampTrunc,
    exp.DateDiff,
    exp.Extract,
    exp.Year,
    exp.Quarter,
    exp.Month,
    exp.Day,
    exp.CurrentDate,
    exp.RowNumber,
    exp.Rank,
    exp.DenseRank,
    exp.Lag,
    exp.Lead,
)

_ALLOWED: frozenset[type[exp.Expression]] = frozenset(_STRUCTURE + _OPERATORS + _FUNCTIONS)

# Arguments a node may carry. Anything else that is set (INTO, FOR UPDATE, TABLESAMPLE,
# OFFSET, time travel, PIVOT, ...) is refused.
_ALLOWED_ARGS: dict[type[exp.Expression], frozenset[str]] = {
    exp.Select: frozenset(
        {"with_", "expressions", "distinct", "from_", "joins", "where", "group", "having", "order", "limit"}
    ),
    exp.Union: frozenset({"with_", "this", "expression", "distinct", "order", "limit"}),
    exp.Intersect: frozenset({"with_", "this", "expression", "distinct", "order", "limit"}),
    exp.Except: frozenset({"with_", "this", "expression", "distinct", "order", "limit"}),
    exp.Table: frozenset({"this", "alias", "db", "catalog"}),
    exp.Join: frozenset({"this", "on", "using", "side", "kind"}),
    exp.With: frozenset({"expressions"}),
    exp.CTE: frozenset({"this", "alias"}),
    exp.Limit: frozenset({"expression"}),
    exp.Column: frozenset({"this", "table"}),
    exp.Group: frozenset({"expressions"}),
    exp.Subquery: frozenset({"this", "alias"}),
}

# Plain names for the refusals a model is most likely to trigger.
_NAMED_CONSTRUCTS: dict[tuple[type[exp.Expression], str], str] = {
    (exp.With, "recursive"): "WITH RECURSIVE",
    (exp.Select, "into"): "SELECT INTO",
    (exp.Select, "offset"): "OFFSET",
    (exp.Select, "locks"): "FOR UPDATE",
    (exp.Select, "qualify"): "QUALIFY",
    (exp.Table, "sample"): "TABLESAMPLE",
    (exp.Table, "version"): "Time travel (FOR ... AS OF)",
    (exp.Join, "method"): "NATURAL and ASOF joins",
    (exp.Limit, "offset"): "OFFSET",
}

_CAST_TYPES = {
    exp.DataType.Type.INT,
    exp.DataType.Type.BIGINT,
    exp.DataType.Type.DOUBLE,
    exp.DataType.Type.DECIMAL,
    exp.DataType.Type.VARCHAR,
    exp.DataType.Type.DATE,
    exp.DataType.Type.TIMESTAMP,
    exp.DataType.Type.BOOLEAN,
}

_SET_OPERATIONS = (exp.Union, exp.Intersect, exp.Except)


def govern(sql: str, access: CallerAccess, database: str, limits: Limits | None = None) -> Decision:
    """Decide on one statement for one caller. Never raises for bad SQL: it rejects."""
    try:
        return _govern(sql, access, database, limits or Limits())
    except _Reject as rejection:
        return Decision(allowed=False, rule=rejection.rule, message=rejection.message)


def _govern(sql: str, access: CallerAccess, database: str, limits: Limits) -> Decision:
    if not sql.strip():
        raise _Reject("empty", "No SQL was given.")
    if len(sql) > limits.max_sql_chars:
        raise _Reject("too_long", f"The statement is longer than {limits.max_sql_chars} characters.")

    root = _parse_single(sql)
    _check_nodes(root)
    _check_joins(root, limits)

    cte_names = _cte_names(root, access)
    granted = _resolve_tables(root, access, database, limits)

    row_filters: dict[str, str] = {}
    for table in granted:
        grant = access.tables[table.name.lower()]
        if grant.row_filter is not None:
            row_filters[grant.table] = grant.row_filter
        table.replace(_governed_subquery(table, access, database))

    _check_columns(root, access, {t.name.lower() for t in granted})
    limit, notes = _apply_limit(root, limits)

    governed_sql = root.sql(dialect=DIALECT, comments=False)
    _verify_output(governed_sql, access, database, cte_names)

    return Decision(
        allowed=True,
        rule="ok",
        message="allowed",
        sql=governed_sql,
        tables=tuple(sorted({t.name.lower() for t in granted})),
        row_filters=row_filters,
        limit=limit,
        notes=tuple(notes),
    )


# --- step 1: one SELECT -------------------------------------------------------------


def _parse_single(sql: str) -> exp.Expression:
    if "\x00" in sql:
        raise _Reject("parse_error", "The statement contains a NUL byte.")
    try:
        statements = [s for s in sqlglot.parse(sql, read=DIALECT) if s is not None]
    except SqlglotError as err:
        raise _Reject("parse_error", f"The statement is not valid SQL: {_first_line(err)}") from err
    if not statements:
        raise _Reject("empty", "No SQL was given.")
    if len(statements) > 1:
        raise _Reject("multiple_statements", "Send exactly one statement. Nothing may follow a semicolon.")
    root = statements[0]
    if isinstance(root, exp.Subquery) and not root.alias:
        root = root.unnest()
    if not isinstance(root, (exp.Select, *_SET_OPERATIONS)):
        kind = "this statement" if isinstance(root, exp.Command) else type(root).__name__.upper()
        raise _Reject("not_a_select", f"Only SELECT statements are allowed, not {kind}.")
    return root


def _first_line(err: Exception) -> str:
    return str(err).strip().splitlines()[0][:200]


# --- step 2: the allow-list ---------------------------------------------------------


def _check_nodes(root: exp.Expression) -> None:
    for node in root.walk():
        kind = type(node)
        if kind not in _ALLOWED:
            if isinstance(node, exp.Anonymous):
                raise _Reject("function_not_allowed", f"The function {node.name.upper()} is not allowed.")
            if isinstance(node, exp.Func):
                raise _Reject("function_not_allowed", f"The function {node.sql_name()} is not allowed.")
            raise _Reject("construct_not_allowed", f"{kind.__name__} is not allowed in a governed query.")

        allowed_args = _ALLOWED_ARGS.get(kind)
        if allowed_args is not None:
            extra = sorted(k for k, v in node.args.items() if v not in (None, False, []) and k not in allowed_args)
            if extra:
                named = _NAMED_CONSTRUCTS.get((kind, extra[0]), f"{kind.__name__} with {', '.join(extra)}")
                raise _Reject("construct_not_allowed", f"{named} is not allowed in a governed query.")

        if isinstance(node, exp.Select) and not node.expressions:
            raise _Reject("parse_error", "The statement is not valid SQL: nothing is selected.")
        if isinstance(node, exp.Table) and not isinstance(node.this, exp.Identifier):
            raise _Reject("construct_not_allowed", "Only named tables can be queried, not table functions.")
        if isinstance(node, exp.Column) and not isinstance(node.this, (exp.Identifier, exp.Star)):
            raise _Reject("construct_not_allowed", "Unsupported column reference.")
        if isinstance(node, exp.DataType) and (node.this not in _CAST_TYPES or node.args.get("nested")):
            raise _Reject("construct_not_allowed", f"CAST to {node.sql(dialect=DIALECT)} is not allowed.")
        if isinstance(node, exp.Limit) and not _is_integer(node.expression):
            raise _Reject("construct_not_allowed", "LIMIT must be a whole number.")


def _is_integer(node: exp.Expression | None) -> bool:
    return isinstance(node, exp.Literal) and not node.is_string and node.this.isdigit()


def _check_joins(root: exp.Expression, limits: Limits) -> None:
    joins = list(root.find_all(exp.Join))
    if len(joins) > limits.max_joins:
        raise _Reject("too_many_joins", f"A statement may have at most {limits.max_joins} joins.")
    for join in joins:
        if join.args.get("using"):
            continue
        condition = join.args.get("on")
        if (join.kind or "").upper() == "CROSS" or condition is None:
            raise _Reject("cross_join", "Every join needs an ON or USING condition. Cross joins are not allowed.")
        if not any(_joins_two_sources(eq) for eq in condition.find_all(exp.EQ)):
            raise _Reject("cross_join", "A join condition must equate a column of one table with a column of another.")


def _joins_two_sources(eq: exp.EQ) -> bool:
    left = {c.table.lower() for c in eq.left.find_all(exp.Column)}
    right = {c.table.lower() for c in eq.right.find_all(exp.Column)}
    if not left or not right:
        return False
    # Unqualified columns cannot be attributed here; column resolution checks them later.
    return "" in left or "" in right or left != right


# --- step 3: table references -------------------------------------------------------


def _cte_names(root: exp.Expression, access: CallerAccess) -> set[str]:
    names: set[str] = set()
    for cte in root.find_all(exp.CTE):
        name = cte.alias.lower()
        if name in access.governed_tables:
            raise _Reject("cte_shadows_table", f"A CTE cannot be named after the table {name}.")
        if name in names:
            raise _Reject("construct_not_allowed", f"The CTE name {name} is used twice.")
        names.add(name)
    return names


def _resolve_tables(root: exp.Expression, access: CallerAccess, database: str, limits: Limits) -> list[exp.Table]:
    """Classify every table reference as a CTE of this statement or a granted table."""
    granted: list[exp.Table] = []
    classified: set[int] = set()
    for scope in traverse_scope(root):
        for table in scope.tables:
            source = scope.sources.get(table.alias_or_name)
            if isinstance(source, Scope):
                if table.db or table.catalog:
                    raise _Reject("table_not_allowed", f"{table.sql(dialect=DIALECT)} is not a table you can query.")
            elif source is table:
                _check_granted(table, access, database)
                granted.append(table)
            else:
                raise _Reject("unresolved_table", f"Cannot resolve the table reference {table.sql(dialect=DIALECT)}.")
            classified.add(id(table))

    for table in root.find_all(exp.Table):
        if id(table) not in classified:
            raise _Reject("unresolved_table", f"Cannot resolve the table reference {table.sql(dialect=DIALECT)}.")
    if not granted and not list(root.find_all(exp.Table)):
        return granted
    if len(granted) > limits.max_table_references:
        raise _Reject("too_many_tables", f"A statement may reference at most {limits.max_table_references} tables.")
    return granted


def _check_granted(table: exp.Table, access: CallerAccess, database: str) -> None:
    catalog, db, name = table.catalog.lower(), table.db.lower(), table.name.lower()
    shown = ".".join(part for part in (catalog, db, name) if part)
    if catalog not in ("", CATALOG) or db not in ("", database) or name not in access.tables:
        raise _Reject("table_not_allowed", f"The table {shown} is not available to your group.")


# --- step 4: the rewrite ------------------------------------------------------------


def _governed_subquery(table: exp.Table, access: CallerAccess, database: str) -> exp.Subquery:
    """(SELECT <visible columns> FROM db.table WHERE <row filter>) AS <alias>."""
    grant = access.tables[table.name.lower()]
    inner = exp.select(*[exp.column(c, quoted=True) for c in grant.columns]).from_(
        exp.table_(grant.table, db=database, quoted=True)
    )
    if grant.row_filter is not None:
        inner = inner.where(sqlglot.parse_one(grant.row_filter, read=DIALECT))
    alias = table.args.get("alias")
    if isinstance(alias, exp.TableAlias) and alias.columns:
        raise _Reject("construct_not_allowed", "Column lists on a table alias are not allowed.")
    return inner.subquery(alias=table.alias_or_name.lower())


# --- step 5: columns ----------------------------------------------------------------


def _check_columns(root: exp.Expression, access: CallerAccess, used_tables: set[str]) -> None:
    """Every column must resolve against what the governed subqueries expose."""
    try:
        qualify(root.copy(), dialect=DIALECT, validate_qualify_columns=True, quote_identifiers=False, identify=False)
    except OptimizeError as err:
        message = _first_line(err)
        name = _unresolved_name(message)
        hidden = {c for t in used_tables for c in access.tables[t].hidden}
        if name is not None and name in hidden:
            raise _Reject("column_restricted", f"The column {name} is restricted for your group.") from err
        if name is not None:
            raise _Reject("unknown_column", f"The column {name} does not exist in the tables you queried.") from err
        raise _Reject("unknown_column", f"A column could not be resolved: {message}") from err
    except SqlglotError as err:
        raise _Reject("unknown_column", f"A column could not be resolved: {_first_line(err)}") from err


def _unresolved_name(message: str) -> str | None:
    # sqlglot words these as: Column 'x' could not be resolved / Unknown column: x
    for quote in ("'", '"'):
        if message.count(quote) >= 2:
            name = message.split(quote)[1]
            return name.split(".")[-1].strip('"').lower()
    if ":" in message:
        return message.rsplit(":", 1)[1].strip().split(".")[-1].strip('"').lower() or None
    return None


# --- step 6: LIMIT ------------------------------------------------------------------


def _apply_limit(root: exp.Expression, limits: Limits) -> tuple[int, list[str]]:
    notes: list[str] = []
    current = root.args.get("limit")
    if isinstance(current, exp.Limit) and _is_integer(current.expression):
        requested = int(current.expression.this)
        limit = min(requested, limits.max_limit)
        if limit < requested:
            notes.append("limit_lowered")
    else:
        limit = limits.default_limit
        notes.append("limit_added")
    root.set("limit", exp.Limit(expression=exp.Literal.number(limit)))
    return limit, notes


# --- step 7: check what will run ----------------------------------------------------


def _verify_output(sql: str, access: CallerAccess, database: str, cte_names: set[str]) -> None:
    """Parse the generated SQL again. Every table in it is db.<granted table> or a CTE."""
    try:
        statements = [s for s in sqlglot.parse(sql, read=DIALECT) if s is not None]
    except SqlglotError as err:  # pragma: no cover - the generator emits what the parser reads
        raise _Reject("internal", "The rewritten statement does not parse.") from err
    if len(statements) != 1:  # pragma: no cover
        raise _Reject("internal", "The rewritten statement is not a single statement.")
    for table in statements[0].find_all(exp.Table):
        name = table.name.lower()
        if table.db:
            if table.catalog or table.db.lower() != database or name not in access.tables:
                raise _Reject("internal", f"The rewritten statement reads {table.sql(dialect=DIALECT)}.")
        elif name not in cte_names:
            raise _Reject("internal", f"The rewritten statement reads the unqualified table {name}.")
    if not isinstance(statements[0].args.get("limit"), exp.Limit):  # pragma: no cover
        raise _Reject("internal", "The rewritten statement has no LIMIT.")
