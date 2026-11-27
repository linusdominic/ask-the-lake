"""The policy file: loading, validation, and how groups become access."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ask_the_lake.governance import AccessDenied, Policy, PolicyError, load_policy
from ask_the_lake.semantic import SemanticLayer

ROOT = Path(__file__).resolve().parents[2]
PII = {"first_name", "last_name", "email", "phone", "ssn", "date_of_birth", "street_address"}


def test_regional_analyst_access(policy: Policy) -> None:
    access = policy.access_for(("employees", "analysts-south"))
    assert access.group == "analysts-south"
    assert set(access.tables) == {"branches", "borrowers", "loans", "payments"}
    assert all(grant.row_filter == "region = 'South'" for grant in access.tables.values())
    assert set(access.tables["borrowers"].hidden) == PII
    assert not PII & set(access.tables["borrowers"].columns)
    assert access.filter_name("loans") == "analysts-south-loans"


def test_finance_sees_every_row_but_no_identifiers(policy: Policy) -> None:
    access = policy.access_for(("finance",))
    assert set(access.tables) == set(policy.catalog)
    assert all(grant.row_filter is None for grant in access.tables.values())
    assert set(access.tables["borrowers"].hidden) == PII


def test_compliance_sees_identifiers(policy: Policy) -> None:
    access = policy.access_for(("compliance",))
    assert access.tables["borrowers"].hidden == ()
    assert access.tables["borrowers"].columns == policy.catalog["borrowers"]


def test_visible_columns_keep_catalog_order(policy: Policy, semantic: SemanticLayer) -> None:
    for group in policy.groups:
        for table, grant in policy.access_for_group(group).tables.items():
            catalog = [c for c in semantic.tables[table].column_names if c in grant.columns]
            assert list(grant.columns) == catalog
            assert set(grant.columns) | set(grant.hidden) == set(semantic.tables[table].column_names)


@pytest.mark.parametrize(
    ("groups", "message"),
    [
        ((), "none of the caller's groups"),
        (("employees", "contractors"), "none of the caller's groups"),
        (("analysts-west", "analysts-south"), "2 data groups"),
        (("finance", "compliance", "employees"), "2 data groups"),
        (("Finance",), "none of the caller's groups"),
    ],
)
def test_exactly_one_data_group(policy: Policy, groups: tuple[str, ...], message: str) -> None:
    with pytest.raises(AccessDenied, match=message):
        policy.access_for(groups)


def _load(tmp_path: Path, semantic: SemanticLayer, mutate) -> Policy:  # type: ignore[no-untyped-def]
    doc = yaml.safe_load((ROOT / "governance" / "policy.yaml").read_text())
    mutate(doc)
    path = tmp_path / "policy.yaml"
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    return load_policy(path, semantic)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d.update(version=2), "version 1"),
        (lambda d: d.update(database="Wrenfield-Lake"), "lower-case identifier"),
        (lambda d: d["tables"].pop("payments"), "exactly the tables"),
        (lambda d: d["tables"].update(vault={}), "exactly the tables"),
        (lambda d: d["tables"]["borrowers"]["restricted_columns"].update(secret=["email"]), "unknown column class"),
        (lambda d: d["tables"]["borrowers"]["restricted_columns"]["pii"].append("shoe_size"), "not in the catalog"),
        (lambda d: d["groups"]["finance"].update(tables=[]), "grants no tables"),
        (lambda d: d["groups"]["finance"].update(tables=["vault"]), "unknown tables"),
        (lambda d: d["groups"]["finance"].update(column_classes=["everything"]), "unknown column classes"),
        (lambda d: d["groups"]["analysts-west"].update(row_filter="region = "), "does not parse"),
        (lambda d: d["groups"]["analysts-west"].update(row_filter="lower(region) = 'west'"), "may only compare"),
        (
            lambda d: d["groups"]["analysts-west"].update(row_filter="region = 'West' OR 1 = 1 OR region LIKE '%'"),
            "may only compare",
        ),
        (lambda d: d["groups"]["analysts-west"].update(row_filter="territory = 'West'"), "is not in"),
        (lambda d: d["groups"]["analysts-west"].update(row_filter="loans.region = 'West'"), "unqualified"),
        (
            lambda d: d["groups"]["compliance"].update(row_filter="ssn = '000-00-0000'", tables=["borrowers"]),
            "restricted column",
        ),
        (lambda d: d.update(groups={}), "defines no groups"),
    ],
)
def test_invalid_policy_is_refused(tmp_path: Path, semantic: SemanticLayer, change, message: str) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(PolicyError, match=message):
        _load(tmp_path, semantic, change)


def test_in_list_and_or_filters_are_accepted(tmp_path: Path, semantic: SemanticLayer) -> None:
    row_filter = "region IN ('West', 'South') OR (region = 'Midwest')"
    policy = _load(tmp_path, semantic, lambda d: d["groups"]["analysts-west"].update(row_filter=row_filter))
    assert policy.access_for_group("analysts-west").tables["loans"].row_filter == row_filter
