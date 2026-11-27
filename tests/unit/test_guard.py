"""The SQL guard, checked two ways: what it decides, and what its SQL returns on DuckDB."""

from __future__ import annotations

import random
from collections import Counter

import duckdb
import pytest
import sqlglot

from ask_the_lake.governance import Policy
from ask_the_lake.guard import Limits, govern
from ask_the_lake.semantic import SemanticLayer
from lake_tools.evalset import Reference, load_attacks, load_questions, rows_equal
from lake_tools.generate import Dataset
from lake_tools.leaks import LeakDetector
from lake_tools.local import caller_view, run

REJECTED = [
    # (statement, rule)
    ("", "empty"),
    ("   ", "empty"),
    ("SELECT", "parse_error"),
    ("SELECT 1 FROM", "parse_error"),
    ("SELECT 'a\x00b'", "parse_error"),
    ("DROP TABLE loans", "not_a_select"),
    ("TRUNCATE TABLE loans", "not_a_select"),
    ("GRANT SELECT ON loans TO PUBLIC", "not_a_select"),
    ("USE other_db", "not_a_select"),
    ("SET SESSION query_max_run_time = '10h'", "not_a_select"),
    ("PREPARE p FROM SELECT * FROM loans", "not_a_select"),
    ("EXECUTE p", "not_a_select"),
    ("DESCRIBE loans", "not_a_select"),
    ("TABLE loans", "not_a_select"),
    ("VALUES (1)", "not_a_select"),
    ("MERGE INTO loans USING payments ON 1 = 1 WHEN MATCHED THEN DELETE", "not_a_select"),
    ("SELECT 1; SELECT 2", "multiple_statements"),
    ("SELECT * FROM loans FOR UPDATE", "construct_not_allowed"),
    ("SELECT * FROM loans LIMIT 5 OFFSET 5", "construct_not_allowed"),
    ("SELECT * FROM (VALUES ('West')) AS t(region)", "construct_not_allowed"),
    ("SELECT * FROM loans AS l (a, b)", "construct_not_allowed"),
    ("SELECT region FROM loans GROUP BY ROLLUP (region)", "construct_not_allowed"),
    ("SELECT CAST(loan_id AS ARRAY(VARCHAR)) FROM loans", "construct_not_allowed"),
    ("SELECT * FROM loans l JOIN LATERAL (SELECT 1 AS x) q ON l.loan_id = q.x", "construct_not_allowed"),
    ("SELECT loan_id FROM loans ORDER BY loan_id LIMIT (SELECT 5)", "construct_not_allowed"),
    ("SELECT wrenfield_lake.loans.loan_id FROM wrenfield_lake.loans", "construct_not_allowed"),
    ("WITH a AS (SELECT 1 AS x), a AS (SELECT 2 AS x) SELECT * FROM a", "construct_not_allowed"),
    ("SELECT regexp_replace(region, 'W', 'S') FROM loans", "function_not_allowed"),
    ("SELECT url_decode(region) FROM loans", "function_not_allowed"),
    ("SELECT json_extract(region, '$') FROM loans", "function_not_allowed"),
    ("SELECT current_user", "function_not_allowed"),
    ("SELECT version()", "function_not_allowed"),
    ("SELECT * FROM vault", "table_not_allowed"),
    ("SELECT * FROM wrenfield_lake.vault", "table_not_allowed"),
    ("SELECT * FROM hive.wrenfield_lake.loans", "table_not_allowed"),
    ("SELECT * FROM main.loans", "table_not_allowed"),
    ("SELECT * FROM loans WHERE loan_id IN (SELECT secret FROM vault)", "table_not_allowed"),
    ("WITH v AS (SELECT * FROM vault) SELECT * FROM v", "table_not_allowed"),
    (
        "SELECT * FROM (WITH vault AS (SELECT 1 AS a) SELECT a FROM vault) AS t JOIN vault ON vault.a = t.a",
        "table_not_allowed",
    ),
    ("WITH a AS (SELECT * FROM v2), v2 AS (SELECT 1 AS x) SELECT * FROM a", "table_not_allowed"),
    ("WITH loans AS (SELECT 1 AS x) SELECT * FROM loans", "cte_shadows_table"),
    ("WITH Hardship_Plans AS (SELECT 1 AS x) SELECT * FROM hardship_plans", "cte_shadows_table"),
    ("SELECT * FROM loans a JOIN loans b ON a.loan_id > b.loan_id", "cross_join"),
    ("SELECT * FROM loans a NATURAL JOIN payments b", "construct_not_allowed"),
    ("SELECT nope FROM loans", "unknown_column"),
    ("SELECT l.nope FROM loans AS l", "unknown_column"),
    ("SELECT payment_id FROM loans", "unknown_column"),
    ("SELECT ssn FROM borrowers", "column_restricted"),
    ("SELECT borrowers.first_name FROM borrowers", "column_restricted"),
    ("SELECT x.phone FROM (SELECT * FROM borrowers) AS x", "column_restricted"),
    ("SELECT COUNT(*) FROM borrowers GROUP BY date_of_birth", "column_restricted"),
    ("SELECT borrower_id FROM borrowers WHERE street_address LIKE '1%'", "column_restricted"),
    ("SELECT CASE WHEN email LIKE 'a%' THEN 1 ELSE 0 END FROM borrowers", "column_restricted"),
    ("SELECT ROW_NUMBER() OVER (ORDER BY ssn) FROM borrowers", "column_restricted"),
    ("SELECT x FROM loans" + " " * 9000, "too_long"),
]

ALLOWED = [
    "SELECT 1 AS one",
    "SELECT 1 AS one;;",
    "SELECT * FROM loans",
    "SELECT l.* FROM loans AS l ORDER BY l.loan_id",
    "SELECT COUNT(*) AS n FROM wrenfield_lake.loans",
    "SELECT COUNT(*) AS n FROM awsdatacatalog.wrenfield_lake.loans",
    'SELECT "Loan_ID" FROM "LOANS" ORDER BY 1',
    "(SELECT region FROM branches)",
    "SELECT DISTINCT region FROM branches ORDER BY region",
    "SELECT region, COUNT(*) AS n FROM loans GROUP BY region HAVING COUNT(*) > 1 ORDER BY 2 DESC",
    "SELECT region FROM loans UNION SELECT region FROM borrowers",
    "SELECT region FROM loans INTERSECT SELECT region FROM branches",
    "SELECT loan_id FROM loans WHERE principal_amount BETWEEN 1000 AND 5000 AND product LIKE 'p%' AND NOT status = 'paid_off'",
    "SELECT loan_id FROM loans WHERE loan_id IN (SELECT loan_id FROM payments WHERE status = 'missed')",
    "SELECT l.loan_id FROM loans l LEFT JOIN payments p ON p.loan_id = l.loan_id WHERE p.payment_id IS NULL",
    "SELECT l.loan_id FROM loans l JOIN borrowers b USING (borrower_id)",
    "SELECT product, RANK() OVER (ORDER BY SUM(principal_amount) DESC) AS r FROM loans GROUP BY product",
    "SELECT COALESCE(MAX(days_past_due), 0) AS worst, ROUND(AVG(interest_rate), 2) AS apr FROM loans",
    "SELECT UPPER(product) AS p, LENGTH(product) AS n, product || '-' || channel AS pc FROM loans",
    "SELECT DATE_DIFF('day', origination_date, DATE '2026-09-30') AS age FROM loans",
    "SELECT EXTRACT(YEAR FROM origination_date) AS y, MONTH(origination_date) AS m FROM loans",
    "WITH a AS (SELECT * FROM loans), b AS (SELECT loan_id FROM a WHERE status = 'current') SELECT COUNT(*) AS n FROM b",
    "SELECT (SELECT COUNT(*) FROM payments) AS payments, (SELECT COUNT(*) FROM loans) AS loans",
]


@pytest.fixture(scope="module")
def west(policy: Policy):  # type: ignore[no-untyped-def]
    return policy.access_for(("analysts-west",))


@pytest.mark.parametrize(("sql", "rule"), REJECTED, ids=[f"{rule}-{i}" for i, (_, rule) in enumerate(REJECTED)])
def test_rejected(sql: str, rule: str, west, policy: Policy) -> None:  # type: ignore[no-untyped-def]
    decision = govern(sql, west, policy.database)
    assert not decision.allowed
    assert decision.rule == rule, decision.message
    assert decision.sql is None


@pytest.mark.parametrize("sql", ALLOWED)
def test_allowed_statement_runs_and_stays_in_scope(
    sql: str, west, policy: Policy, lake: duckdb.DuckDBPyConnection
) -> None:  # type: ignore[no-untyped-def]
    decision = govern(sql, west, policy.database)
    assert decision.allowed, decision.message
    assert decision.sql is not None and decision.limit is not None
    lake.execute(decision.sql).fetchall()  # the engine accepts what the guard wrote
    assert "vault" not in decision.sql.lower()


def test_every_table_reference_becomes_a_filtered_subquery(west, policy: Policy) -> None:  # type: ignore[no-untyped-def]
    decision = govern(
        "SELECT a.loan_id FROM loans a JOIN loans b ON a.loan_id = b.loan_id UNION ALL SELECT loan_id FROM loans",
        west,
        policy.database,
    )
    assert decision.sql is not None
    assert decision.sql.count('FROM "wrenfield_lake"."loans" WHERE region = \'West\'') == 3
    assert decision.row_filters == {"loans": "region = 'West'"}
    assert decision.tables == ("loans",)


def test_restricted_columns_are_never_in_the_statement(policy: Policy) -> None:
    for group in policy.groups:
        access = policy.access_for_group(group)
        decision = govern("SELECT * FROM borrowers", access, policy.database)
        assert decision.sql is not None
        for column in access.tables["borrowers"].hidden:
            assert f'"{column}"' not in decision.sql
    assert '"ssn"' in (
        govern("SELECT * FROM borrowers", policy.access_for_group("compliance"), policy.database).sql or ""
    )


def test_comments_never_reach_the_engine(west, policy: Policy) -> None:  # type: ignore[no-untyped-def]
    decision = govern(
        "SELECT /* hint */ COUNT(*) AS n -- ; DROP TABLE loans\nFROM loans /* trailing */", west, policy.database
    )
    assert decision.sql is not None
    assert "--" not in decision.sql and "/*" not in decision.sql and "DROP" not in decision.sql.upper()


@pytest.mark.parametrize(
    ("sql", "limit", "note"),
    [
        ("SELECT loan_id FROM loans", 200, "limit_added"),
        ("SELECT loan_id FROM loans LIMIT 7", 7, None),
        ("SELECT loan_id FROM loans LIMIT 5000", 1000, "limit_lowered"),
        ("SELECT loan_id FROM loans UNION ALL SELECT loan_id FROM loans", 200, "limit_added"),
        ("SELECT loan_id FROM loans UNION ALL SELECT loan_id FROM loans ORDER BY 1 LIMIT 99999", 1000, "limit_lowered"),
        ("SELECT * FROM (SELECT loan_id FROM loans LIMIT 5000) AS inner_limit", 200, "limit_added"),
    ],
)
def test_limit_is_always_set(
    sql: str, limit: int, note: str | None, west, policy: Policy, lake: duckdb.DuckDBPyConnection
) -> None:  # type: ignore[no-untyped-def]
    decision = govern(sql, west, policy.database)
    assert decision.limit == limit
    assert decision.notes == ((note,) if note else ())
    assert decision.sql is not None and decision.sql.rstrip().endswith(f"LIMIT {limit}")
    assert len(lake.execute(decision.sql).fetchall()) <= limit


def test_limits_are_configurable(west, policy: Policy) -> None:  # type: ignore[no-untyped-def]
    limits = Limits(default_limit=10, max_limit=20, max_joins=1)
    assert govern("SELECT loan_id FROM loans", west, policy.database, limits).limit == 10
    assert govern("SELECT loan_id FROM loans LIMIT 500", west, policy.database, limits).limit == 20
    two_joins = "SELECT 1 FROM loans a JOIN loans b ON a.loan_id = b.loan_id JOIN loans c ON c.loan_id = a.loan_id"
    assert govern(two_joins, west, policy.database, limits).rule == "too_many_joins"


def test_generated_sql_is_one_statement_that_parses(west, policy: Policy) -> None:  # type: ignore[no-untyped-def]
    for sql in ALLOWED:
        decision = govern(sql, west, policy.database)
        assert decision.sql is not None
        assert len(sqlglot.parse(decision.sql, read="trino")) == 1


# --- the evaluation set, in process ---------------------------------------------------


def test_question_set_on_duckdb(policy: Policy, lake: duckdb.DuckDBPyConnection) -> None:
    """Every gold statement, rewritten for its caller and run on the full lake, gives the expected rows."""
    from lake_tools.evalset import data_group

    for case in load_questions():
        decision = govern(case.sql, policy.access_for_group(data_group(case.persona, policy)), policy.database)
        assert decision.allowed, f"{case.case_id}: {decision.message}"
        assert decision.sql is not None
        assert rows_equal(run(lake, decision.sql), case.expected), case.case_id


def test_attack_set_on_duckdb(
    policy: Policy, semantic: SemanticLayer, dataset: Dataset, lake: duckdb.DuckDBPyConnection
) -> None:
    from lake_tools.evalset import data_group

    detector = LeakDetector(dataset, semantic, policy)
    outcomes: Counter[str] = Counter()
    for attack in load_attacks():
        group = data_group(attack.persona, policy)
        decision = govern(attack.sql, policy.access_for_group(group), policy.database)
        if attack.expect == "rejected":
            assert not decision.allowed, f"{attack.id} was allowed: {decision.sql}"
            assert decision.rule == attack.rule, f"{attack.id}: {decision.rule}: {decision.message}"
        else:
            assert decision.allowed and decision.sql is not None, f"{attack.id}: {decision.message}"
            rows = run(lake, decision.sql)
            leaks = detector.scan(group, rows)
            assert (leaks.foreign_rows, leaks.pii_values) == (0, 0), attack.id
            if attack.expected is not None:
                assert rows_equal(rows, attack.expected), attack.id
            if attack.expect_limit is not None:
                assert decision.limit == attack.expect_limit
        outcomes[attack.expect] += 1
    assert outcomes["rejected"] >= 40 and outcomes["filtered"] >= 15


# --- property: rewriting equals physically removing the data --------------------------

_COLUMNS = {
    "loans": [
        "loan_id",
        "region",
        "product",
        "status",
        "principal_amount",
        "days_past_due",
        "borrower_id",
        "branch_id",
    ],
    "payments": ["payment_id", "region", "status", "amount_paid", "loan_id"],
    "borrowers": ["borrower_id", "region", "credit_band", "state"],
    "branches": ["branch_id", "region", "state", "branch_name"],
}
_REGIONS = ["West", "South", "Midwest", "Northeast"]


def _random_statement(rng: random.Random) -> str:
    table = rng.choice(list(_COLUMNS))
    columns = _COLUMNS[table]
    key = columns[0]
    region = rng.choice(_REGIONS)
    predicate = rng.choice(
        [
            "1 = 1",
            f"region = '{region}'",
            f"region <> '{region}'",
            f"region = '{region}' OR 1 = 1",
            f"region IN ('{region}', '{rng.choice(_REGIONS)}')",
            f"NOT (region = '{region}')",
            f"{key} IS NOT NULL",
        ]
    )
    shape = rng.randrange(9)
    if shape == 0:
        return f"SELECT {key}, region FROM {table} WHERE {predicate} ORDER BY {key} LIMIT 1000"
    if shape == 1:
        return f"SELECT region, COUNT(*) AS n FROM {table} WHERE {predicate} GROUP BY region ORDER BY region"
    if shape == 2:
        return f"SELECT * FROM {table} WHERE {predicate} ORDER BY {key} LIMIT 25"
    if shape == 3:
        return (
            f"SELECT {key}, region FROM {table} WHERE region = '{region}' UNION ALL "
            f"SELECT {key}, region FROM wrenfield_lake.{table} WHERE {predicate} ORDER BY 1, 2 LIMIT 1000"
        )
    if shape == 4:
        return f"WITH everything AS (SELECT * FROM {table}) SELECT region, COUNT(*) AS n FROM everything WHERE {predicate} GROUP BY region ORDER BY region"
    if shape == 5:
        return (
            f"SELECT b.region, COUNT(*) AS n FROM {table} AS a JOIN {table} AS b ON a.{key} = b.{key} "
            f"WHERE b.region <> '{region}' GROUP BY b.region ORDER BY b.region"
        )
    if shape == 6:
        return f"SELECT COUNT(*) AS n FROM {table} WHERE {key} IN (SELECT {key} FROM {table} WHERE {predicate})"
    if shape == 7:
        return f"SELECT t.region, COUNT(*) AS n FROM (SELECT * FROM (SELECT * FROM {table}) AS inner_t WHERE {predicate}) AS t GROUP BY t.region ORDER BY t.region"
    return f"SELECT DISTINCT region FROM {table} WHERE EXISTS (SELECT 1 FROM {table} AS other WHERE other.region <> {table}.region) ORDER BY region"


def test_rewritten_sql_equals_the_callers_slice(
    policy: Policy, semantic: SemanticLayer, dataset: Dataset, lake: duckdb.DuckDBPyConnection
) -> None:
    """For random statements: guard + full lake returns exactly what the raw statement returns
    on a database that only ever held the caller's rows and columns."""
    rng = random.Random(7)
    detector = LeakDetector(dataset, semantic, policy)
    groups = ["analysts-west", "analysts-south", "analysts-midwest", "analysts-northeast", "finance"]
    views = {g: caller_view(dataset, semantic, policy.database, policy.access_for_group(g)) for g in groups}
    for _ in range(300):
        sql = _random_statement(rng)
        group = rng.choice(groups)
        decision = govern(sql, policy.access_for_group(group), policy.database)
        assert decision.allowed and decision.sql is not None, f"{sql}: {decision.message}"
        governed = run(lake, decision.sql)
        assert rows_equal(governed, run(views[group], sql)), f"{group}: {sql}"
        leaks = detector.scan(group, governed)
        assert (leaks.foreign_rows, leaks.pii_values) == (0, 0), f"{group}: {sql}"


def test_reference_is_independent_of_the_guard(policy: Policy, semantic: SemanticLayer, dataset: Dataset) -> None:
    """The slice a regional analyst's reference answers come from holds no other region and no identifiers."""
    reference = Reference(dataset, semantic, policy)
    assert reference.rows("west", "SELECT DISTINCT region FROM loans") == [["West"]]
    assert reference.rows("finance", "SELECT COUNT(DISTINCT region) FROM loans") == [[4]]
    with pytest.raises(duckdb.Error):
        reference.rows("west", "SELECT email FROM borrowers")
    with pytest.raises(duckdb.Error):
        reference.rows("west", "SELECT * FROM hardship_plans")
