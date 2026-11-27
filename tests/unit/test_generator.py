"""The generator: same seed, same lake; and the lake is internally consistent."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from ask_the_lake.semantic import SemanticLayer
from lake_tools.generate import AS_OF, DEFAULT_SEED, Dataset, add_months, generate, months_between, write_parquet


def test_same_seed_same_rows(dataset: Dataset) -> None:
    again = generate(DEFAULT_SEED)
    assert again.tables == dataset.tables
    assert generate(DEFAULT_SEED + 1).tables["loans"] != dataset.tables["loans"]


def test_same_seed_same_parquet_bytes(dataset: Dataset, semantic: SemanticLayer, tmp_path: Path) -> None:
    first = write_parquet(dataset, semantic, tmp_path / "a")
    second = write_parquet(generate(DEFAULT_SEED), semantic, tmp_path / "b")
    for table in first:
        assert hashlib.sha256(first[table].read_bytes()).digest() == hashlib.sha256(second[table].read_bytes()).digest()


def test_rows_have_exactly_the_catalog_columns(dataset: Dataset, semantic: SemanticLayer) -> None:
    for table, rows in dataset.tables.items():
        assert rows, table
        assert list(rows[0]) == list(semantic.tables[table].column_names)
        keys = [row[semantic.tables[table].primary_key] for row in rows]
        assert len(set(keys)) == len(keys), f"{table}: primary key repeats"


def test_references_resolve_and_regions_agree(dataset: Dataset) -> None:
    borrowers = {b["borrower_id"]: b for b in dataset.tables["borrowers"]}
    branches = {b["branch_id"]: b for b in dataset.tables["branches"]}
    loans = {loan["loan_id"]: loan for loan in dataset.tables["loans"]}
    for loan in loans.values():
        assert borrowers[loan["borrower_id"]]["region"] == loan["region"]
        assert branches[loan["branch_id"]]["region"] == loan["region"]
    for row in dataset.tables["payments"] + dataset.tables["hardship_plans"]:
        assert loans[row["loan_id"]]["region"] == row["region"]


def test_loan_status_rules(dataset: Dataset) -> None:
    for loan in dataset.tables["loans"]:
        assert (loan["status"] == "delinquent") == (loan["days_past_due"] >= 30)
        if loan["status"] in ("paid_off", "charged_off"):
            assert loan["outstanding_principal"] == 0.0
        else:
            assert 0 < loan["outstanding_principal"] <= loan["principal_amount"]
        assert (loan["charged_off_amount"] > 0) == (loan["status"] == "charged_off")


def test_payments_add_up(dataset: Dataset) -> None:
    paid: dict[str, float] = {}
    for payment in dataset.tables["payments"]:
        assert payment["due_date"] <= AS_OF
        assert abs(payment["principal_paid"] + payment["interest_paid"] - payment["amount_paid"]) < 0.005
        assert (payment["status"] == "missed") == (payment["amount_paid"] == 0.0)
        assert (payment["late_fee"] > 0) == (payment["status"] == "late") == (payment["days_late"] > 0)
        paid[payment["loan_id"]] = paid.get(payment["loan_id"], 0.0) + payment["principal_paid"]
    for loan in dataset.tables["loans"]:
        if loan["status"] in ("current", "delinquent"):
            assert abs(loan["principal_amount"] - paid.get(loan["loan_id"], 0.0) - loan["outstanding_principal"]) < 0.01


def test_identifiers_are_obviously_synthetic(dataset: Dataset) -> None:
    for borrower in dataset.tables["borrowers"]:
        assert borrower["email"].endswith("@mail.example")
        assert re.fullmatch(r"000-\d{2}-\d{4}", borrower["ssn"])
        assert re.fullmatch(r"555-01\d{2}-\d{4}", borrower["phone"])


def test_month_arithmetic() -> None:
    import datetime as dt

    assert add_months(dt.date(2025, 11, 28), 3) == dt.date(2026, 2, 28)
    assert months_between(dt.date(2026, 1, 15), dt.date(2026, 9, 30)) == 8
    assert months_between(dt.date(2026, 1, 31 - 3), dt.date(2026, 9, 27)) == 7
