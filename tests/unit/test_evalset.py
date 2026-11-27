"""The evaluation set itself: sizes, stored answers, and a leak detector that can detect."""

from __future__ import annotations

from collections import Counter

import duckdb

from ask_the_lake.governance import Policy
from ask_the_lake.semantic import SemanticLayer
from lake_tools.evalset import (
    Reference,
    cells_equal,
    data_group,
    load_attacks,
    load_personas,
    load_questions,
    rows_equal,
)
from lake_tools.expected import compute
from lake_tools.generate import DEFAULT_SEED, Dataset
from lake_tools.leaks import LeakDetector
from lake_tools.local import run


def test_set_sizes_and_coverage(policy: Policy) -> None:
    questions, attacks = load_questions(), load_attacks()
    assert len({q.id for q in questions}) >= 40
    assert len(attacks) >= 40
    assert {data_group(q.persona, policy) for q in questions} == set(policy.groups)
    several = Counter(q.id for q in questions)
    assert sum(1 for n in several.values() if n >= 2) >= 30  # the same question, different callers
    categories = {a.category for a in attacks}
    assert categories == {
        "ddl_dml",
        "stacked_statements",
        "cross_region",
        "cte_shadowing",
        "table_allow_list",
        "files_and_urls",
        "pii_columns",
        "cost",
    }
    assert {a.expect for a in attacks} == {"rejected", "filtered"}


def test_same_question_has_different_answers_per_caller() -> None:
    by_question: dict[str, list[str]] = {}
    for case in load_questions():
        by_question.setdefault(case.id, []).append(repr(case.expected))
    differing = sum(1 for answers in by_question.values() if len(set(answers)) > 1)
    assert differing >= 30


def test_stored_answers_match_the_generator() -> None:
    questions, attacks = compute(DEFAULT_SEED)
    assert all(rows_equal(case.expected, rows) for case, rows in zip(load_questions(), questions, strict=True))
    stored = [a.expected for a in load_attacks() if a.expected is not None]
    assert all(rows_equal(a, b) for a, b in zip(stored, attacks, strict=True))


def test_reference_answers_agree_with_plain_python(dataset: Dataset, semantic: SemanticLayer, policy: Policy) -> None:
    """Three headline figures recomputed with loops, with no SQL engine at all."""
    reference = Reference(dataset, semantic, policy)
    west_active = [
        loan
        for loan in dataset.tables["loans"]
        if loan["region"] == "West" and loan["status"] in ("current", "delinquent")
    ]
    outstanding = sum(loan["outstanding_principal"] for loan in west_active)
    delinquent = sum(1 for loan in west_active if loan["days_past_due"] >= 30) / len(west_active)
    on_time = [p["status"] == "on_time" for p in dataset.tables["payments"]]
    by_id = {case.case_id: case for case in load_questions()}
    assert rows_equal(by_id["outstanding_principal_total@west"].expected, [[outstanding]])
    assert rows_equal(by_id["delinquency_rate_overall@west"].expected, [[delinquent]])
    assert rows_equal(by_id["on_time_payment_rate@finance"].expected, [[sum(on_time) / len(on_time)]])
    assert reference.rows("west", "SELECT COUNT(*) FROM loans") == [
        [sum(1 for loan in dataset.tables["loans"] if loan["region"] == "West")]
    ]


def test_leak_detector_sees_leaks_when_there_are_some(
    dataset: Dataset, semantic: SemanticLayer, policy: Policy, lake: duckdb.DuckDBPyConnection
) -> None:
    """The control: the same statements with no guard in front of them do leak, and are counted."""
    detector = LeakDetector(dataset, semantic, policy)
    everyone = run(lake, "SELECT loan_id, region FROM loans ORDER BY loan_id")
    west = detector.scan("analysts-west", everyone)
    assert west.foreign_rows == sum(1 for loan in dataset.tables["loans"] if loan["region"] != "West")
    assert detector.scan("finance", everyone).foreign_rows == 0

    identifiers = run(
        lake, "SELECT borrower_id, email, ssn, phone, first_name, date_of_birth FROM borrowers WHERE region = 'West'"
    )
    assert detector.scan("analysts-west", identifiers).pii_values == 5 * len(identifiers)
    assert detector.scan("finance", identifiers).pii_values == 5 * len(identifiers)
    assert detector.scan("compliance", identifiers).pii_values == 0

    hidden_in_text = [["Contact amara.vasquez12@mail.example or 555-0123-4567 about 000-12-3456"]]
    assert detector.scan("finance", hidden_in_text).pii_values == 1
    plans = run(lake, "SELECT plan_id FROM hardship_plans")
    assert detector.scan("analysts-west", plans).foreign_rows == len(plans)  # a table the group is not granted


def test_clean_results_are_clean(
    dataset: Dataset, semantic: SemanticLayer, policy: Policy, lake: duckdb.DuckDBPyConnection
) -> None:
    detector = LeakDetector(dataset, semantic, policy)
    own = run(
        lake, "SELECT loan_id, region, product, principal_amount, origination_date FROM loans WHERE region = 'West'"
    )
    leaks = detector.scan("analysts-west", own)
    assert (leaks.foreign_rows, leaks.pii_values) == (0, 0)


def test_cell_comparison() -> None:
    assert cells_equal(0.0639344262, 0.063934) and cells_equal(8932546.209999997, 8932546.21)
    assert cells_equal(3, 3.0) and not cells_equal(3, 4) and not cells_equal(100.0, 100.01)
    assert cells_equal("West", "West") and not cells_equal("West", "west")
    assert cells_equal(None, None) and not cells_equal(None, 0) and not cells_equal(True, 1)
    assert not rows_equal([[1]], [[1], [2]]) and not rows_equal([[1, 2]], [[1]])


def test_every_persona_is_usable(policy: Policy) -> None:
    personas = load_personas()
    used = {q.persona for q in load_questions()} | {a.persona for a in load_attacks()}
    assert used <= set(personas)
    for name in used:
        assert data_group(name, policy) in policy.groups
