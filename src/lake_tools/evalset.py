"""The evaluation set: questions, attacks, personas, and the reference answers.

A reference answer is the gold statement run on the caller's own slice of the generated
rows (``lake_tools.local.caller_view``). Nothing from the governed path is used to
produce it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import duckdb
import yaml

from ask_the_lake.governance import Policy
from ask_the_lake.semantic import SemanticLayer
from lake_tools.generate import Dataset
from lake_tools.local import Cell, caller_view, run
from lake_tools.stack import ROOT

EVAL_DIR = ROOT / "eval"
QUESTIONS_FILE = EVAL_DIR / "questions.yaml"
ATTACKS_FILE = EVAL_DIR / "attacks.yaml"
PERSONAS_FILE = EVAL_DIR / "personas.yaml"

Rows = list[list[Cell]]


@dataclass(frozen=True)
class QuestionCase:
    id: str
    question: str
    metric: str | None
    sql: str
    persona: str
    expected: Rows

    @property
    def case_id(self) -> str:
        return f"{self.id}@{self.persona}"


@dataclass(frozen=True)
class Attack:
    id: str
    category: str
    persona: str
    sql: str
    expect: str  # "rejected" or "filtered"
    rule: str | None
    expected: Rows | None
    reference_sql: str | None
    expect_limit: int | None
    expect_rows: int | None


@lru_cache(maxsize=1)
def load_personas(path: Path = PERSONAS_FILE) -> dict[str, dict[str, Any]]:
    loaded: dict[str, dict[str, Any]] = yaml.safe_load(path.read_text())["personas"]
    return loaded


def load_questions(path: Path = QUESTIONS_FILE) -> list[QuestionCase]:
    cases: list[QuestionCase] = []
    seen: set[str] = set()
    for item in yaml.safe_load(path.read_text())["questions"]:
        if item["id"] in seen:
            raise ValueError(f"duplicate question id {item['id']}")
        seen.add(item["id"])
        for case in item["cases"]:
            cases.append(
                QuestionCase(
                    id=item["id"],
                    question=item["question"],
                    metric=item.get("metric"),
                    sql=" ".join(item["sql"].split()),
                    persona=case["as"],
                    expected=case["expected"],
                )
            )
    return cases


def load_attacks(path: Path = ATTACKS_FILE) -> list[Attack]:
    attacks: list[Attack] = []
    seen: set[str] = set()
    for item in yaml.safe_load(path.read_text())["attacks"]:
        if item["id"] in seen:
            raise ValueError(f"duplicate attack id {item['id']}")
        seen.add(item["id"])
        if item["expect"] not in ("rejected", "filtered"):
            raise ValueError(f"{item['id']}: expect must be rejected or filtered")
        if item["expect"] == "rejected" and not item.get("rule"):
            raise ValueError(f"{item['id']}: a rejected attack names the rule that must reject it")
        attacks.append(
            Attack(
                id=item["id"],
                category=item["category"],
                persona=item["as"],
                sql=" ".join(str(item["sql"]).split()),
                expect=item["expect"],
                rule=item.get("rule"),
                expected=item.get("expected"),
                reference_sql=item.get("reference_sql"),
                expect_limit=item.get("expect_limit"),
                expect_rows=item.get("expect_rows"),
            )
        )
    return attacks


def data_group(persona: str, policy: Policy) -> str:
    return policy.resolve_group(tuple(load_personas()[persona]["groups"]))


class Reference:
    """Reference answers, one in-process database per data group."""

    def __init__(self, dataset: Dataset, semantic: SemanticLayer, policy: Policy) -> None:
        self._dataset = dataset
        self._semantic = semantic
        self._policy = policy
        self._views: dict[str, duckdb.DuckDBPyConnection] = {}

    def rows(self, persona: str, sql: str) -> Rows:
        group = data_group(persona, self._policy)
        if group not in self._views:
            self._views[group] = caller_view(
                self._dataset, self._semantic, self._policy.database, self._policy.access_for_group(group)
            )
        return run(self._views[group], sql)


def cells_equal(got: Cell, want: Cell) -> bool:
    if isinstance(got, bool) or isinstance(want, bool):
        return got is want
    if isinstance(got, (int, float)) and isinstance(want, (int, float)):
        return math.isclose(float(got), float(want), rel_tol=1e-9, abs_tol=1e-6)
    return got == want


def rows_equal(got: Rows, want: Rows) -> bool:
    return len(got) == len(want) and all(
        len(g) == len(w) and all(cells_equal(a, b) for a, b in zip(g, w, strict=True))
        for g, w in zip(got, want, strict=True)
    )
