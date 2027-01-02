"""MCP ``tools/call`` handler for the Linear connector scaffold.

Consumes AMW-forwarded ``_meta`` keys, validates schemas, enforces allowlists
and phase gates, derives create UUIDs, and builds GraphQL mutations. Network
I/O is delegated to an injected transport; the default transport refuses live
calls.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .allowlist import (
    AllowlistConfig,
    ResolvedTarget,
    TargetAllowlist,
    check_create_targets,
)
from .auth import AuthConfig, assert_phase_allows_tool, default_auth_config
from .errors import AdapterError, TargetNotAllowedError
from .graphql import GraphQLRequest, build_issue_lookup, build_mutation
from .idempotency import (
    derive_client_uuid_v4,
    extract_amw_meta,
    tool_supports_client_id,
)
from .schemas import validate_tool_arguments
from .tools import list_tools
from .transport import ForbiddenLiveTransport, GraphQLTransport


@dataclass(frozen=True, slots=True)
class ToolCallResult:
    content: list[dict[str, Any]]
    structured_content: dict[str, Any] | None
    is_error: bool
    graphql_request: GraphQLRequest | None = None


class LinearConnector:
    def __init__(
        self,
        *,
        auth: AuthConfig | None = None,
        allowlist: AllowlistConfig | None = None,
        dedupe_secret: bytes | str = b"test-dedupe-secret-not-for-production",
        transport: GraphQLTransport | None = None,
    ) -> None:
        self.auth = auth or default_auth_config()
        self.allowlist = TargetAllowlist(
            allowlist
            or AllowlistConfig(
                allowed_team_ids=frozenset(),
                allowed_project_ids=frozenset(),
                enforce_projects=False,
            )
        )
        self.dedupe_secret = dedupe_secret
        self.transport = transport or ForbiddenLiveTransport()

    def list_tool_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "name": tool.name,
                "description": tool.description,
                "inputSchema": tool.input_schema,
            }
            for tool in list_tools(self.auth)
        ]

    def handle_tools_call(
        self,
        *,
        name: str,
        arguments: Mapping[str, Any] | None,
        meta: Mapping[str, Any] | None,
    ) -> ToolCallResult:
        try:
            return self._handle(name=name, arguments=dict(arguments or {}), meta=meta)
        except AdapterError as exc:
            return ToolCallResult(
                content=[{"type": "text", "text": f"{exc.reason_code}: {exc.message}"}],
                structured_content={
                    "error": {"reason_code": exc.reason_code, "message": exc.message}
                },
                is_error=True,
            )

    def _handle(
        self,
        *,
        name: str,
        arguments: dict[str, Any],
        meta: Mapping[str, Any] | None,
    ) -> ToolCallResult:
        assert_phase_allows_tool(self.auth, name)
        self.auth.reject_blocked_fields(arguments)
        amw_meta = extract_amw_meta(meta)
        validated = validate_tool_arguments(name, arguments)

        client_id: str | None = None
        if tool_supports_client_id(name):
            client_id = derive_client_uuid_v4(
                tool_name=name,
                idempotency_key=amw_meta.idempotency_key,
                dedupe_secret=self.dedupe_secret,
                wallet_scope=amw_meta.wallet_scope,
            )
        if name == "linear.issue.create":
            # Create arguments carry teamId/projectId for direct allowlist checks.
            check_create_targets(self.allowlist, validated)
        else:
            # Updates, comments, and status changes resolve the issue team first.
            self._enforce_target_via_lookup(name, validated)

        request = build_mutation(name, validated, client_id=client_id)
        response = self.transport.execute(request)
        structured = self._structured_success(
            name=name,
            response=response,
            client_id=client_id,
            invocation_id=amw_meta.invocation_id,
            idempotency_key=amw_meta.idempotency_key,
        )
        summary = structured.get("summary", f"Completed {name}")
        return ToolCallResult(
            content=[{"type": "text", "text": summary}],
            structured_content=structured,
            is_error=False,
            graphql_request=request,
        )

    def _enforce_target_via_lookup(self, name: str, arguments: dict[str, Any]) -> None:
        issue_id = arguments.get("id") or arguments.get("issueId")
        if not isinstance(issue_id, str) or not issue_id:
            raise TargetNotAllowedError(
                f"{name} requires an issue id for allowlist lookup",
                reason_code="linear_target_not_allowed",
            )
        lookup = build_issue_lookup(issue_id)
        body = self.transport.execute(lookup)
        issue = ((body.get("data") or {}).get("issue")) if isinstance(body, dict) else None
        if not isinstance(issue, dict):
            raise TargetNotAllowedError(
                f"issue {issue_id!r} not found for allowlist check",
                reason_code="linear_target_not_allowed",
            )
        team = issue.get("team") or {}
        project = issue.get("project") or {}
        team_id = team.get("id") if isinstance(team, dict) else None
        project_id = project.get("id") if isinstance(project, dict) else None
        if not isinstance(team_id, str) or not team_id:
            raise TargetNotAllowedError(
                f"issue {issue_id!r} has no team id for allowlist check",
                reason_code="linear_target_not_allowed",
            )
        self.allowlist.check_resolved(
            ResolvedTarget(
                team_id=team_id,
                project_id=project_id if isinstance(project_id, str) else None,
            )
        )

    def _structured_success(
        self,
        *,
        name: str,
        response: dict[str, Any],
        client_id: str | None,
        invocation_id: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        data = response.get("data") if isinstance(response, dict) else None
        linear_payload: dict[str, Any] = {}
        summary = f"Completed {name}"
        if isinstance(data, dict):
            if "issueCreate" in data:
                issue = (data["issueCreate"] or {}).get("issue") or {}
                linear_payload = _issue_payload(issue)
                identifier = linear_payload.get("identifier")
                summary = f"Created {identifier}" if identifier else summary
            elif "commentCreate" in data:
                comment = (data["commentCreate"] or {}).get("comment") or {}
                linear_payload = {
                    "id": comment.get("id"),
                    "url": comment.get("url"),
                }
                issue = comment.get("issue") or {}
                if isinstance(issue, dict):
                    linear_payload["issueId"] = issue.get("id")
                    linear_payload["identifier"] = issue.get("identifier")
                summary = "Created comment"
            elif "issueUpdate" in data:
                issue = (data["issueUpdate"] or {}).get("issue") or {}
                linear_payload = _issue_payload(issue)
                identifier = linear_payload.get("identifier")
                summary = f"Updated {identifier}" if identifier else summary

        result: dict[str, Any] = {
            "linear": linear_payload,
            "amw": {
                "invocation_id": invocation_id,
                "idempotency_key": idempotency_key,
                "tool": name,
            },
            "summary": summary,
        }
        if client_id is not None:
            result["amw_linear_dedupe"] = {
                "client_supplied_id": client_id,
                "strategy": "derived_uuid_v4",
            }
        else:
            result["amw_linear_dedupe"] = {
                "client_supplied_id": None,
                "strategy": "gateway_at_most_one_dispatch",
                "note": (
                    "issueUpdate has no client id; guarantee boundary is "
                    "at-most-one gateway dispatch per key until live-tested"
                ),
            }
        return result


def _issue_payload(issue: dict[str, Any]) -> dict[str, Any]:
    team = issue.get("team") or {}
    project = issue.get("project") or {}
    state = issue.get("state") or {}
    return {
        "id": issue.get("id"),
        "identifier": issue.get("identifier"),
        "url": issue.get("url"),
        "title": issue.get("title"),
        "teamId": team.get("id") if isinstance(team, dict) else None,
        "projectId": project.get("id") if isinstance(project, dict) else None,
        "stateId": state.get("id") if isinstance(state, dict) else None,
    }
