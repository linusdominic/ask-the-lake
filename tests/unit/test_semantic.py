"""The semantic layer loads, is consistent with itself, and its metrics run."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest
import yaml

from ask_the_lake.governance import Policy
from ask_the_lake.guard import govern
from ask_the_lake.semantic import SemanticError, SemanticLayer, expression_columns, load_semantic_layer

ROOT = Path(__file__).resolve().parents[2]


def test_catalog_shape(semantic: SemanticLayer) -> None:
    assert set(semantic.tables) == {"branches", "borrowers", "loans", "payments", "hardship_plans"}
    assert set(semantic.subject_areas) == {"lending", "servicing"}
    assert len(semantic.metrics) >= 15
    assert semantic.tables["loans"].column("principal_amount").unit == "usd"


def test_every_metric_uses_columns_of_its_table(semantic: SemanticLayer) -> None:
    for metric in semantic.metrics.values():
        known = set(semantic.tables[metric.table].column_names)
        used = expression_columns(metric.expression) | {c for f in metric.filters for c in expression_columns(f)}
        assert used <= known, metric.name
        assert set(metric.dimensions) <= known, metric.name


def test_every_metric_and_example_runs_through_the_guard(
    semantic: SemanticLayer, policy: Policy, lake: duckdb.DuckDBPyConnection
) -> None:
    finance = policy.access_for_group("finance")
    statements = [m.sql() for m in semantic.metrics.values()] + [e.sql for e in semantic.examples]
    for sql in statements:
        decision = govern(sql, finance, policy.database)
        assert decision.allowed and decision.sql is not None, f"{sql}: {decision.message}"
        assert lake.execute(decision.sql).fetchall()


def test_metric_lookup_by_synonym(semantic: SemanticLayer) -> None:
    assert semantic.find_metric("delinquency_rate") is semantic.metrics["delinquency_rate"]
    assert semantic.find_metric("DQ rate") is semantic.metrics["delinquency_rate"]
    assert semantic.find_metric("Portfolio Balance") is semantic.metrics["outstanding_principal"]
    assert semantic.find_metric("weighted average apr") is semantic.metrics["weighted_average_apr"]
    assert semantic.find_metric("churn") is None


def test_weighted_apr_differs_from_the_naive_average(lake: duckdb.DuckDBPyConnection, semantic: SemanticLayer) -> None:
    """The reason the metric is defined: a plain AVG is a different number."""
    weighted = lake.execute(semantic.metrics["weighted_average_apr"].sql()).fetchone()
    naive = lake.execute("SELECT AVG(interest_rate) FROM loans").fetchone()
    assert weighted is not None and naive is not None
    assert naive[0] - weighted[0] > 0.5


def _write(tmp_path: Path, mutate) -> Path:  # type: ignore[no-untyped-def]
    for source in sorted((ROOT / "semantic").glob("*.yaml")):
        doc = yaml.safe_load(source.read_text())
        mutate(doc)
        (tmp_path / source.name).write_text(yaml.safe_dump(doc, sort_keys=False))
    return tmp_path


def _lending(doc: dict, change) -> None:  # type: ignore[no-untyped-def, type-arg]
    if doc["subject_area"] == "lending":
        change(doc)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d["metrics"][0].update(expression="SUM(no_such_column)"), "not in loans"),
        (lambda d: d["metrics"][0].update(expression="principal_amount + 1"), "must be an aggregate"),
        (lambda d: d["metrics"][0].update(expression="SUM(("), "cannot parse"),
        (lambda d: d["metrics"][0].update(filters=["nope = 1"]), "not in loans"),
        (lambda d: d["metrics"][0].update(dimensions=["email"]), "not in loans"),
        (lambda d: d["metrics"][0].update(time_column="status"), "must be a date column"),
        (lambda d: d["metrics"][0].update(table="nowhere"), "unknown table"),
        (lambda d: d["metrics"][0].update(unit="furlongs"), "unknown unit"),
        (lambda d: d["metrics"][1].update(synonyms=["loan count"]), "names both"),
        (lambda d: d["metrics"].append(dict(d["metrics"][0])), "defined twice"),
        (lambda d: d["joins"][0].update(left="loans.nope"), "not a known table.column"),
        (lambda d: d["joins"][0].update(relationship="many_to_many"), "unknown relationship"),
        (lambda d: d["tables"][0]["columns"][0].update(type="uuid"), "unknown type"),
        (lambda d: d["tables"][0].update(primary_key="nope"), "is not a column"),
        (lambda d: d["tables"][0]["columns"].append(dict(d["tables"][0]["columns"][0])), "duplicate column"),
        (lambda d: d["tables"][0]["columns"][0].update(name="Branch_ID"), "lower case"),
        (lambda d: d["examples"][0].update(sql="DROP TABLE loans"), "must be one SELECT"),
        (lambda d: d["examples"][0].update(sql="SELECT * FROM nowhere"), "unknown table"),
        (lambda d: d["examples"][0].update(metric="nope"), "unknown metric"),
    ],
)
def test_inconsistent_files_are_refused(tmp_path: Path, change, message: str) -> None:  # type: ignore[no-untyped-def]
    directory = _write(tmp_path, lambda doc: _lending(doc, change))
    with pytest.raises(SemanticError, match=message):
        load_semantic_layer(directory)


def test_empty_directory_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SemanticError, match="no semantic files"):
        load_semantic_layer(tmp_path)
