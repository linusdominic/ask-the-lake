"""The Athena client wrapper, against a scripted fake of the three API calls it makes."""

from __future__ import annotations

from typing import Any

import pytest

from ask_the_lake.athena import AthenaError, AthenaRunner, convert


class FakeAthena:
    def __init__(self, states: list[str], pages: list[dict[str, Any]], reason: str = "") -> None:
        self.states = states
        self.pages = pages
        self.reason = reason
        self.started: dict[str, Any] = {}
        self.stopped = False
        self.result_calls: list[dict[str, Any]] = []

    def start_query_execution(self, **kwargs: Any) -> dict[str, str]:
        self.started = kwargs
        return {"QueryExecutionId": "q-1"}

    def get_query_execution(self, QueryExecutionId: str) -> dict[str, Any]:
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return {
            "QueryExecution": {
                "Status": {"State": state, "StateChangeReason": self.reason},
                "Statistics": {"DataScannedInBytes": 4096, "EngineExecutionTimeInMillis": 12},
            }
        }

    def stop_query_execution(self, QueryExecutionId: str) -> None:
        self.stopped = True

    def get_query_results(self, **kwargs: Any) -> dict[str, Any]:
        self.result_calls.append(kwargs)
        return self.pages[len(self.result_calls) - 1]


def _page(rows: list[list[str | None]], token: str | None = None) -> dict[str, Any]:
    page: dict[str, Any] = {
        "ResultSet": {
            "Rows": [{"Data": [{"VarCharValue": v} if v is not None else {} for v in row]} for row in rows],
            "ResultSetMetadata": {
                "ColumnInfo": [
                    {"Name": "region", "Type": "varchar"},
                    {"Name": "n", "Type": "bigint"},
                    {"Name": "rate", "Type": "double"},
                ]
            },
        }
    }
    if token:
        page["NextToken"] = token
    return page


def test_runs_in_the_workgroup_and_converts_types() -> None:
    client = FakeAthena(
        ["QUEUED", "RUNNING", "SUCCEEDED"],
        [_page([["region", "n", "rate"], ["West", "724", "0.0639"], ["South", "671", None]])],
    )
    result = AthenaRunner(client, workgroup="lake-wg", database="wrenfield_lake", poll_seconds=0).run(
        "SELECT 1", max_rows=10
    )
    assert client.started == {
        "QueryString": "SELECT 1",
        "WorkGroup": "lake-wg",
        "QueryExecutionContext": {"Database": "wrenfield_lake", "Catalog": "AwsDataCatalog"},
    }
    assert "ResultConfiguration" not in client.started  # the workgroup decides where results go
    assert result.columns == ("region", "n", "rate") and result.types == ("varchar", "bigint", "double")
    assert result.rows == [["West", 724, 0.0639], ["South", 671, None]]
    assert (result.bytes_scanned, result.engine_ms, result.truncated, result.query_execution_id) == (
        4096,
        12,
        False,
        "q-1",
    )


def test_pages_until_there_is_no_token() -> None:
    pages = [
        _page([["region", "n", "rate"], ["West", "1", "1.0"]], token="t1"),
        _page([["South", "2", "2.0"]], token="t2"),
        _page([["Midwest", "3", "3.0"]]),
    ]
    client = FakeAthena(["SUCCEEDED"], pages)
    result = AthenaRunner(client, workgroup="w", database="d").run("SELECT 1", max_rows=10)
    assert [row[0] for row in result.rows] == ["West", "South", "Midwest"]
    assert [call.get("NextToken") for call in client.result_calls] == [None, "t1", "t2"]


def test_stops_at_max_rows() -> None:
    pages = [
        _page([["region", "n", "rate"], ["West", "1", "1.0"], ["South", "2", "2.0"]], token="t1"),
        _page([["Midwest", "3", "3.0"]]),
    ]
    client = FakeAthena(["SUCCEEDED"], pages)
    result = AthenaRunner(client, workgroup="w", database="d").run("SELECT 1", max_rows=2)
    assert len(result.rows) == 2 and result.truncated
    assert len(client.result_calls) == 2


def test_a_data_row_equal_to_the_header_on_a_later_page_is_kept() -> None:
    pages = [_page([["region", "n", "rate"]], token="t1"), _page([["region", "1", "1.0"]])]
    result = AthenaRunner(FakeAthena(["SUCCEEDED"], pages), workgroup="w", database="d").run("SELECT 1", max_rows=5)
    assert result.rows == [["region", 1, 1.0]]


@pytest.mark.parametrize("state", ["FAILED", "CANCELLED"])
def test_failed_query_raises_with_the_reason(state: str) -> None:
    client = FakeAthena([state], [], reason="Bytes scanned limit was exceeded")
    with pytest.raises(AthenaError, match="Bytes scanned limit was exceeded") as raised:
        AthenaRunner(client, workgroup="w", database="d").run("SELECT 1", max_rows=5)
    assert raised.value.query_execution_id == "q-1"


def test_query_past_the_deadline_is_stopped() -> None:
    client = FakeAthena(["RUNNING"], [])
    with pytest.raises(AthenaError, match="cancelled after 0 seconds"):
        AthenaRunner(client, workgroup="w", database="d", timeout_seconds=0, poll_seconds=0).run("SELECT 1", max_rows=5)
    assert client.stopped


@pytest.mark.parametrize(
    ("value", "kind", "expected"),
    [
        ("12", "integer", 12),
        ("12", "bigint", 12),
        ("1.50", "decimal", 1.5),
        ("0.25", "double", 0.25),
        ("true", "boolean", True),
        ("false", "boolean", False),
        ("2026-09-30", "date", "2026-09-30"),
        ("West", "varchar", "West"),
        ("", "varchar", ""),
        ("", "bigint", None),
        ("", "double", None),
        (None, "varchar", None),
        (None, "bigint", None),
    ],
)
def test_convert(value: str | None, kind: str, expected: object) -> None:
    assert convert(value, kind) == expected
