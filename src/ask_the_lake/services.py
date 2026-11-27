"""Wiring: build everything a request needs from the settings, once per process."""

from __future__ import annotations

import datetime as dt
import threading
from dataclasses import dataclass
from typing import Any

import boto3

from ask_the_lake.athena import AthenaRunner
from ask_the_lake.audit import AuditLog
from ask_the_lake.config import Settings
from ask_the_lake.governance import Policy, load_policy
from ask_the_lake.identity import Caller, TokenVerifier
from ask_the_lake.query import GovernedQueryPath
from ask_the_lake.semantic import SemanticLayer, load_semantic_layer
from ask_the_lake.tools import LakeTools


class AthenaAccess:
    """Athena clients, one identity per data group.

    With ``LAKE_QUERY_ROLE_ARN_TEMPLATE`` set, each query runs as the group's own IAM
    role, assumed with the caller's subject as the session name. Lake Formation grants
    that role only the group's data cells filters, so the lake enforces the same rows
    and columns a second time, and CloudTrail shows who each query was for. Without the
    template the process's own credentials are used.
    """

    def __init__(self, settings: Settings, database: str, session: Any | None = None) -> None:
        self._settings = settings
        self._database = database
        self._session = session or boto3.session.Session()
        self._lock = threading.Lock()
        self._default: Any | None = None
        self._assumed: dict[tuple[str, str], tuple[Any, dt.datetime]] = {}

    def runner_for(self, caller: Caller, group: str) -> AthenaRunner:
        return AthenaRunner(
            self._client(caller, group),
            workgroup=self._settings.workgroup,
            database=self._database,
            timeout_seconds=self._settings.query_timeout_seconds,
        )

    def _client(self, caller: Caller, group: str) -> Any:
        template = self._settings.query_role_arn_template
        with self._lock:
            if template is None:
                if self._default is None:
                    self._default = self._session.client("athena")
                return self._default
            key = (group, caller.session_name)
            cached = self._assumed.get(key)
            now = dt.datetime.now(dt.UTC)
            if cached is not None and cached[1] - now > dt.timedelta(minutes=5):
                return cached[0]
            credentials = self._session.client("sts").assume_role(
                RoleArn=template.format(group=group), RoleSessionName=caller.session_name, DurationSeconds=900
            )["Credentials"]
            client = self._session.client(
                "athena",
                aws_access_key_id=credentials["AccessKeyId"],
                aws_secret_access_key=credentials["SecretAccessKey"],
                aws_session_token=credentials["SessionToken"],
            )
            if len(self._assumed) > 256:
                self._assumed.clear()
            self._assumed[key] = (client, credentials["Expiration"])
            return client


@dataclass(frozen=True)
class Services:
    settings: Settings
    semantic: SemanticLayer
    policy: Policy
    verifier: TokenVerifier
    path: GovernedQueryPath

    def tools_for(self, caller: Caller, *, channel: str, question: str | None = None) -> LakeTools:
        return LakeTools(
            caller=caller,
            semantic=self.semantic,
            policy=self.policy,
            path=self.path,
            channel=channel,
            question=question,
            result_rows=self.settings.tool_result_rows,
        )


def build_services(settings: Settings, session: Any | None = None) -> Services:
    session = session or boto3.session.Session()
    semantic = load_semantic_layer(settings.semantic_dir)
    policy = load_policy(settings.policy_path, semantic)
    verifier = TokenVerifier(
        issuer=settings.jwt_issuer,
        audience=settings.jwt_audience,
        groups_claim=settings.jwt_groups_claim,
        jwks_url=settings.jwt_jwks_url,
        public_key_pem=settings.jwt_public_key_file.read_text() if settings.jwt_public_key_file else None,
    )
    access = AthenaAccess(settings, policy.database, session)
    path = GovernedQueryPath(
        policy=policy,
        runner_for=access.runner_for,
        audit=AuditLog(session.client("s3"), settings.audit_bucket, settings.audit_prefix),
        limits=settings.limits,
    )
    return Services(settings=settings, semantic=semantic, policy=policy, verifier=verifier, path=path)
