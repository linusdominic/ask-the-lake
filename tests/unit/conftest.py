"""Shared fixtures. Nothing here needs Docker, the emulator or the network."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from pathlib import Path
from typing import Any

import duckdb
import pytest

from ask_the_lake.athena import AthenaError, QueryResult
from ask_the_lake.audit import AuditLog
from ask_the_lake.governance import Policy, load_policy
from ask_the_lake.identity import Caller
from ask_the_lake.query import GovernedQueryPath
from ask_the_lake.semantic import SemanticLayer, load_semantic_layer
from lake_tools.generate import Dataset, generate
from lake_tools.local import full_database, normalise

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="session")
def semantic() -> SemanticLayer:
    return load_semantic_layer(ROOT / "semantic")


@pytest.fixture(scope="session")
def policy(semantic: SemanticLayer) -> Policy:
    return load_policy(ROOT / "governance" / "policy.yaml", semantic)


@pytest.fixture(scope="session")
def dataset() -> Dataset:
    return generate()


@pytest.fixture(scope="session")
def lake(dataset: Dataset, semantic: SemanticLayer, policy: Policy) -> duckdb.DuckDBPyConnection:
    """Every row and column, plus a table the policy does not know about."""
    con = full_database(dataset, semantic, policy.database)
    con.execute("CREATE TABLE vault (secret VARCHAR)")
    con.execute("INSERT INTO vault VALUES ('the-vault-secret')")
    return con


class DuckDBRunner:
    """Stands in for AthenaRunner: same interface, runs on the in-process lake."""

    def __init__(self, con: duckdb.DuckDBPyConnection) -> None:
        self._con = con
        self.statements: list[str] = []

    def run(self, sql: str, max_rows: int) -> QueryResult:
        self.statements.append(sql)
        try:
            cursor = self._con.cursor().execute(sql)
        except duckdb.Error as err:
            raise AthenaError(f"query failed: {err}", "local") from err
        rows = [[normalise(v) for v in row] for row in cursor.fetchall()]
        return QueryResult(
            query_execution_id=str(uuid.uuid4()),
            columns=tuple(d[0] for d in cursor.description),
            types=tuple(str(d[1]) for d in cursor.description),
            rows=rows[:max_rows],
            truncated=len(rows) > max_rows,
            bytes_scanned=0,
            engine_ms=0,
        )


class MemoryS3:
    """The one S3 call the audit log makes."""

    def __init__(self) -> None:
        self.objects: dict[str, dict[str, Any]] = {}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str) -> None:
        self.objects[f"{Bucket}/{Key}"] = json.loads(Body)

    def records(self) -> list[dict[str, Any]]:
        return list(self.objects.values())


@pytest.fixture
def runner(lake: duckdb.DuckDBPyConnection) -> DuckDBRunner:
    return DuckDBRunner(lake)


@pytest.fixture
def audit_store() -> MemoryS3:
    return MemoryS3()


@pytest.fixture
def path(policy: Policy, runner: DuckDBRunner, audit_store: MemoryS3) -> GovernedQueryPath:
    return GovernedQueryPath(
        policy=policy, runner_for=lambda caller, group: runner, audit=AuditLog(audit_store, "audit-bucket")
    )  # type: ignore[arg-type,return-value]


WEST = Caller("maria.west", ("analysts-west", "employees"))
SOUTH = Caller("sam.south", ("analysts-south",))
FINANCE = Caller("fatima.finance", ("finance", "employees"))
COMPLIANCE = Caller("carl.compliance", ("compliance",))
AS_OF = dt.date(2026, 9, 30)
