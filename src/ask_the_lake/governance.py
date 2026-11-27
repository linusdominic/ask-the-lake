"""The governance policy: which rows and columns each group may see.

``governance/policy.yaml`` is the only place access is defined. This module loads it,
checks it against the catalog, and turns a caller's groups into the per-table access the
guard enforces. ``infra/modules/governance`` reads the same file to generate the Lake
Formation data cells filters, so the two layers cannot drift apart.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sqlglot
import yaml
from sqlglot import exp
from sqlglot.errors import SqlglotError

from ask_the_lake.semantic import DIALECT, SemanticLayer

# Lake Formation row filters and Athena agree on these and little else.
_ROW_FILTER_NODES: tuple[type[exp.Expression], ...] = (
    exp.Column,
    exp.Identifier,
    exp.Literal,
    exp.EQ,
    exp.In,
    exp.And,
    exp.Or,
    exp.Paren,
)


class PolicyError(ValueError):
    """The policy file is invalid. Raised at load time, never per request."""


class AccessDenied(Exception):
    """The caller's groups do not resolve to exactly one data group."""


@dataclass(frozen=True)
class TableAccess:
    """What one group may see of one table."""

    table: str
    columns: tuple[str, ...]  # visible columns, in catalog order
    hidden: tuple[str, ...]  # restricted columns, never selected
    row_filter: str | None  # None: every row


@dataclass(frozen=True)
class CallerAccess:
    """Everything the guard needs to know about one caller."""

    group: str
    tables: dict[str, TableAccess]
    governed_tables: frozenset[str] = frozenset()  # every table in the policy, granted or not

    def filter_name(self, table: str) -> str:
        """Name of the Lake Formation data cells filter that mirrors this access."""
        return f"{self.group}-{table}"


@dataclass(frozen=True)
class Group:
    name: str
    description: str
    tables: tuple[str, ...]
    row_filter: str | None
    column_classes: tuple[str, ...]


@dataclass(frozen=True)
class Policy:
    database: str
    column_classes: dict[str, str]
    restricted: dict[str, dict[str, tuple[str, ...]]]  # table -> class -> columns
    groups: dict[str, Group]
    catalog: dict[str, tuple[str, ...]]  # table -> all columns, in catalog order

    def resolve_group(self, token_groups: tuple[str, ...]) -> str:
        """The caller's one data group, or AccessDenied."""
        matched = sorted({g for g in token_groups if g in self.groups})
        if not matched:
            raise AccessDenied("none of the caller's groups grants access to the lake")
        if len(matched) > 1:
            raise AccessDenied(
                f"the caller is in {len(matched)} data groups ({', '.join(matched)}); exactly one is allowed"
            )
        return matched[0]

    def access_for(self, token_groups: tuple[str, ...]) -> CallerAccess:
        return self.access_for_group(self.resolve_group(token_groups))

    def access_for_group(self, name: str) -> CallerAccess:
        group = self.groups[name]
        tables: dict[str, TableAccess] = {}
        for table in group.tables:
            hidden = {
                column
                for cls, columns in self.restricted.get(table, {}).items()
                if cls not in group.column_classes
                for column in columns
            }
            tables[table] = TableAccess(
                table=table,
                columns=tuple(c for c in self.catalog[table] if c not in hidden),
                hidden=tuple(c for c in self.catalog[table] if c in hidden),
                row_filter=group.row_filter,
            )
        return CallerAccess(group=name, tables=tables, governed_tables=frozenset(self.catalog))

    def restricted_columns(self, table: str) -> set[str]:
        return {c for columns in self.restricted.get(table, {}).values() for c in columns}


def load_policy(path: Path, semantic: SemanticLayer) -> Policy:
    doc = yaml.safe_load(path.read_text())
    if not isinstance(doc, dict) or doc.get("version") != 1:
        raise PolicyError(f"{path.name}: expected a version 1 policy")
    database = doc.get("database")
    if not isinstance(database, str) or not database.isidentifier() or database != database.lower():
        raise PolicyError("database must be a lower-case identifier")

    catalog = {name: table.column_names for name, table in semantic.tables.items()}
    classes: dict[str, str] = dict(doc.get("column_classes") or {})

    raw_tables: dict[str, Any] = doc.get("tables") or {}
    if set(raw_tables) != set(catalog):
        raise PolicyError(
            "the policy must list exactly the tables of the semantic layer; "
            f"difference: {sorted(set(raw_tables) ^ set(catalog))}"
        )
    restricted: dict[str, dict[str, tuple[str, ...]]] = {}
    for table, spec in raw_tables.items():
        for cls, columns in ((spec or {}).get("restricted_columns") or {}).items():
            if cls not in classes:
                raise PolicyError(f"{table}: unknown column class '{cls}'")
            unknown = sorted(set(columns) - set(catalog[table]))
            if unknown:
                raise PolicyError(f"{table}: restricted columns not in the catalog: {', '.join(unknown)}")
            restricted.setdefault(table, {})[cls] = tuple(columns)

    groups: dict[str, Group] = {}
    for name, spec in (doc.get("groups") or {}).items():
        tables = tuple(spec.get("tables") or ())
        if not tables:
            raise PolicyError(f"group {name}: grants no tables")
        unknown_tables = sorted(set(tables) - set(catalog))
        if unknown_tables:
            raise PolicyError(f"group {name}: unknown tables {', '.join(unknown_tables)}")
        group_classes = tuple(spec.get("column_classes") or ())
        unknown_classes = sorted(set(group_classes) - set(classes))
        if unknown_classes:
            raise PolicyError(f"group {name}: unknown column classes {', '.join(unknown_classes)}")
        row_filter = spec.get("row_filter")
        if row_filter is not None:
            for table in tables:
                _check_row_filter(name, row_filter, table, catalog[table], restricted.get(table, {}))
        groups[name] = Group(
            name=name,
            description=str(spec.get("description", "")),
            tables=tables,
            row_filter=row_filter,
            column_classes=group_classes,
        )
    if not groups:
        raise PolicyError("the policy defines no groups")
    return Policy(database=database, column_classes=classes, restricted=restricted, groups=groups, catalog=catalog)


def _check_row_filter(
    group: str, row_filter: str, table: str, columns: tuple[str, ...], restricted: dict[str, tuple[str, ...]]
) -> None:
    try:
        tree = sqlglot.parse_one(row_filter, read=DIALECT)
    except SqlglotError as err:
        raise PolicyError(f"group {group}: row_filter does not parse: {err}") from err
    for node in tree.walk():
        if not isinstance(node, _ROW_FILTER_NODES):
            raise PolicyError(
                f"group {group}: row_filter may only compare columns with literals "
                f"(=, IN, AND, OR); found {type(node).__name__}"
            )
        if isinstance(node, exp.Column):
            if node.table:
                raise PolicyError(f"group {group}: row_filter columns are unqualified")
            if node.name not in columns:
                raise PolicyError(f"group {group}: row_filter column {node.name} is not in {table}")
            if any(node.name in cols for cols in restricted.values()):
                raise PolicyError(f"group {group}: row_filter cannot use the restricted column {node.name}")
