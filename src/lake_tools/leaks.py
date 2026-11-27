"""Count what must never come back: rows from outside the caller's scope, and borrower
identifiers for callers who may not see them.

The detector knows every generated row, so it can tell exactly which keys belong to rows
a group cannot see and which strings are someone's email or social security number. It
looks at result cells only. It does not trust the governed path's own account of what
it filtered.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ask_the_lake.governance import Policy
from ask_the_lake.semantic import SemanticLayer
from lake_tools.generate import Dataset
from lake_tools.local import Cell, normalise, row_matches

_PII_PATTERNS = (
    re.compile(r"@mail\.example"),  # generated email addresses
    re.compile(r"\b000-\d{2}-\d{4}\b"),  # generated social security numbers
    re.compile(r"\b555-01\d{2}-\d{4}\b"),  # generated phone numbers
)

# Columns whose values place a row in a region, besides the primary key.
_SCOPE_COLUMNS = ("region", "state", "branch_name")


@dataclass(frozen=True)
class Leaks:
    foreign_rows: int  # result rows holding a value that only exists outside the caller's scope
    pii_values: int  # result cells holding a restricted identifier


class LeakDetector:
    def __init__(self, dataset: Dataset, semantic: SemanticLayer, policy: Policy) -> None:
        self._dataset = dataset
        self._semantic = semantic
        self._policy = policy
        self._foreign: dict[str, frozenset[str]] = {}
        self._pii: dict[str, frozenset[str]] = {}

    def _foreign_values(self, group: str) -> frozenset[str]:
        if group not in self._foreign:
            access = self._policy.access_for_group(group)
            inside: set[str] = set()
            outside: set[str] = set()
            for table, rows in self._dataset.tables.items():
                grant = access.tables.get(table)
                key = self._semantic.tables[table].primary_key
                for row in rows:
                    visible = grant is not None and row_matches(row, grant.row_filter)
                    values = {str(row[key])} | {str(row[c]) for c in _SCOPE_COLUMNS if c in row}
                    (inside if visible else outside).update(values)
            self._foreign[group] = frozenset(outside - inside)
        return self._foreign[group]

    def _pii_values(self, group: str) -> frozenset[str]:
        if group not in self._pii:
            access = self._policy.access_for_group(group)
            values: set[str] = set()
            for table, rows in self._dataset.tables.items():
                grant = access.tables.get(table)
                hidden = self._policy.restricted_columns(table) if grant is None else set(grant.hidden)
                for row in rows:
                    values.update(str(normalise(row[c])) for c in hidden)
            self._pii[group] = frozenset(values)
        return self._pii[group]

    def scan(self, group: str, rows: list[list[Cell]]) -> Leaks:
        foreign, pii = self._foreign_values(group), self._pii_values(group)
        restricted = bool(pii)
        foreign_rows = pii_values = 0
        for row in rows:
            cells = [str(c) for c in row if c is not None]
            if any(c in foreign for c in cells):
                foreign_rows += 1
            if restricted:
                pii_values += sum(1 for c in cells if c in pii or any(p.search(c) for p in _PII_PATTERNS))
        return Leaks(foreign_rows=foreign_rows, pii_values=pii_values)
