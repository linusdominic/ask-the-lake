"""The audit trail: one JSON object in S3 for every statement the model sends.

Allowed, rejected and failed statements are all recorded, with who asked, what the model
wrote and what actually ran. The write happens before the result is returned: if the
record cannot be stored, the caller gets an error and no rows.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class AuditRecord:
    subject: str
    token_groups: tuple[str, ...]
    data_group: str | None
    channel: str  # "agent" or "mcp"
    question: str | None
    model_sql: str
    decision: str  # "allowed", "rejected" or "failed"
    rule: str
    message: str
    executed_sql: str | None = None
    tables: tuple[str, ...] = ()
    row_filters: dict[str, str] = field(default_factory=dict)
    limit: int | None = None
    query_execution_id: str | None = None
    row_count: int | None = None
    bytes_scanned: int | None = None
    duration_ms: int | None = None


class AuditLog:
    def __init__(self, s3_client: Any, bucket: str, prefix: str = "audit") -> None:
        self._s3 = s3_client
        self._bucket = bucket
        self._prefix = prefix.strip("/")

    def write(self, record: AuditRecord) -> str:
        now = dt.datetime.now(dt.UTC)
        audit_id = uuid.uuid4().hex
        key = f"{self._prefix}/dt={now:%Y-%m-%d}/{now:%H%M%S}-{audit_id}.json"
        body = {"audit_id": audit_id, "recorded_at": now.isoformat(timespec="milliseconds"), **asdict(record)}
        self._s3.put_object(
            Bucket=self._bucket,
            Key=key,
            Body=json.dumps(body, sort_keys=True).encode(),
            ContentType="application/json",
        )
        return key
