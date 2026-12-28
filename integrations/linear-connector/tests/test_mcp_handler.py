"""Mocked MCP tools/call handler: meta extraction and GraphQL payload generation."""

from __future__ import annotations

import uuid

import pytest

from amw_linear.idempotency import derive_client_uuid_v4
from amw_linear.mcp_handler import LinearConnector
from amw_linear.transport import ForbiddenLiveTransport, RecordingTransport
from tests.helpers import ALLOWED_PROJECT, ALLOWED_TEAM, DEDUPE_SECRET, OTHER_TEAM


def _issue_create_response(*, identifier: str = "ENG-101") -> dict:
    return {
        "data": {
            "issueCreate": {
                "success": True,
                "issue": {
                    "id": "issue-uuid",
                    "identifier": identifier,
                    "url": "https://linear.app/example/issue/ENG-101",
                    "title": "Scaffold",
                    "team": {"id": ALLOWED_TEAM},
                    "project": {"id": ALLOWED_PROJECT},
                    "state": {"id": "state-1", "name": "Todo", "type": "unstarted"},
                },
            }
        }
    }


def _issue_lookup_response(*, team_id: str = ALLOWED_TEAM) -> dict:
    return {
        "data": {
            "issue": {
                "id": "issue-uuid",
                "identifier": "ENG-9",
                "team": {"id": team_id},
                "project": {"id": ALLOWED_PROJECT},
            }
        }
    }


def test_create_builds_graphql_with_derived_id(
    phase1_connector: LinearConnector,
    recording_transport: RecordingTransport,
    amw_meta: dict[str, str],
) -> None:
    recording_transport.queue(_issue_create_response())
    result = phase1_connector.handle_tools_call(
        name="linear.issue.create",
        arguments={
            "teamId": ALLOWED_TEAM,
            "title": "Scaffold",
            "projectId": ALLOWED_PROJECT,
        },
        meta=amw_meta,
    )
    assert result.is_error is False
    assert result.content[0]["text"] == "Created ENG-101"
    assert recording_transport.calls[0].operation_name == "AmwIssueCreate"
    input_payload = recording_transport.calls[0].variables["input"]
    expected_id = derive_client_uuid_v4(
        tool_name="linear.issue.create",
        idempotency_key=amw_meta["io.agentmiddleware/idempotency_key"],
        dedupe_secret=DEDUPE_SECRET,
        wallet_scope=amw_meta["io.agentmiddleware/wallet_id"],
    )
    assert input_payload["id"] == expected_id
    assert uuid.UUID(input_payload["id"]).version == 4
    assert input_payload["teamId"] == ALLOWED_TEAM
    assert input_payload["title"] == "Scaffold"
    assert result.structured_content is not None
    assert result.structured_content["amw"]["invocation_id"] == "inv-001"
    assert result.structured_content["amw"]["idempotency_key"] == "partner-key-001"
    assert result.structured_content["amw_linear_dedupe"]["client_supplied_id"] == expected_id


def test_missing_meta_refuses_before_transport(
    phase1_connector: LinearConnector,
    recording_transport: RecordingTransport,
) -> None:
    result = phase1_connector.handle_tools_call(
        name="linear.issue.create",
        arguments={"teamId": ALLOWED_TEAM, "title": "x"},
        meta={},
    )
    assert result.is_error is True
    assert "linear_meta_missing" in result.content[0]["text"]
    assert recording_transport.calls == []


def test_create_deny_allowlist_no_transport(
    phase1_connector: LinearConnector,
    recording_transport: RecordingTransport,
    amw_meta: dict[str, str],
) -> None:
    result = phase1_connector.handle_tools_call(
        name="linear.issue.create",
        arguments={"teamId": OTHER_TEAM, "title": "x"},
        meta=amw_meta,
    )
    assert result.is_error is True
    assert "linear_target_not_allowed" in result.content[0]["text"]
    assert recording_transport.calls == []


def test_update_looks_up_issue_then_mutates(
    phase1_connector: LinearConnector,
    recording_transport: RecordingTransport,
    amw_meta: dict[str, str],
) -> None:
    recording_transport.queue(_issue_lookup_response())
    recording_transport.queue(
        {
            "data": {
                "issueUpdate": {
                    "success": True,
                    "issue": {
                        "id": "issue-uuid",
                        "identifier": "ENG-9",
                        "url": "https://linear.app/example/issue/ENG-9",
                        "title": "New title",
                        "team": {"id": ALLOWED_TEAM},
                        "project": {"id": ALLOWED_PROJECT},
                        "state": {"id": "state-1", "name": "Todo", "type": "unstarted"},
                        "updatedAt": "2026-12-28T00:00:00.000Z",
                    },
                }
            }
        }
    )
    result = phase1_connector.handle_tools_call(
        name="linear.issue.update",
        arguments={"id": "ENG-9", "title": "New title"},
        meta=amw_meta,
    )
    assert result.is_error is False
    assert recording_transport.calls[0].operation_name == "AmwIssueLookup"
    assert recording_transport.calls[1].operation_name == "AmwIssueUpdate"
    assert recording_transport.calls[1].variables == {
        "id": "ENG-9",
        "input": {"title": "New title"},
    }
    assert result.structured_content is not None
    assert result.structured_content["amw_linear_dedupe"]["client_supplied_id"] is None
    assert (
        result.structured_content["amw_linear_dedupe"]["strategy"] == "gateway_at_most_one_dispatch"
    )


def test_update_deny_out_of_scope_team(
    phase1_connector: LinearConnector,
    recording_transport: RecordingTransport,
    amw_meta: dict[str, str],
) -> None:
    recording_transport.queue(_issue_lookup_response(team_id=OTHER_TEAM))
    result = phase1_connector.handle_tools_call(
        name="linear.issue.update",
        arguments={"id": "ENG-9", "title": "New title"},
        meta=amw_meta,
    )
    assert result.is_error is True
    assert "linear_target_not_allowed" in result.content[0]["text"]
    assert len(recording_transport.calls) == 1
    assert recording_transport.calls[0].operation_name == "AmwIssueLookup"


def test_phase1_blocks_comment_tool(
    phase1_connector: LinearConnector,
    recording_transport: RecordingTransport,
    amw_meta: dict[str, str],
) -> None:
    result = phase1_connector.handle_tools_call(
        name="linear.comment.create",
        arguments={"issueId": "ENG-9", "body": "hi"},
        meta=amw_meta,
    )
    assert result.is_error is True
    assert "linear_phase_gated" in result.content[0]["text"]
    assert recording_transport.calls == []


def test_phase2_comment_create(
    phase2_connector: LinearConnector,
    recording_transport: RecordingTransport,
    amw_meta: dict[str, str],
) -> None:
    recording_transport.queue(_issue_lookup_response())
    recording_transport.queue(
        {
            "data": {
                "commentCreate": {
                    "success": True,
                    "comment": {
                        "id": "comment-uuid",
                        "url": "https://linear.app/example/comment/1",
                        "issue": {
                            "id": "issue-uuid",
                            "identifier": "ENG-9",
                            "team": {"id": ALLOWED_TEAM},
                        },
                    },
                }
            }
        }
    )
    result = phase2_connector.handle_tools_call(
        name="linear.comment.create",
        arguments={"issueId": "ENG-9", "body": "Ship it"},
        meta=amw_meta,
    )
    assert result.is_error is False
    assert recording_transport.calls[0].operation_name == "AmwIssueLookup"
    assert recording_transport.calls[1].operation_name == "AmwCommentCreate"
    comment_input = recording_transport.calls[1].variables["input"]
    expected_id = derive_client_uuid_v4(
        tool_name="linear.comment.create",
        idempotency_key=amw_meta["io.agentmiddleware/idempotency_key"],
        dedupe_secret=DEDUPE_SECRET,
        wallet_scope=amw_meta["io.agentmiddleware/wallet_id"],
    )
    assert comment_input["id"] == expected_id
    assert comment_input["body"] == "Ship it"


def test_phase2_set_status(
    phase2_connector: LinearConnector,
    recording_transport: RecordingTransport,
    amw_meta: dict[str, str],
) -> None:
    recording_transport.queue(_issue_lookup_response())
    recording_transport.queue(
        {
            "data": {
                "issueUpdate": {
                    "success": True,
                    "issue": {
                        "id": "issue-uuid",
                        "identifier": "ENG-9",
                        "url": "https://linear.app/example/issue/ENG-9",
                        "state": {
                            "id": "state-done",
                            "name": "Done",
                            "type": "completed",
                        },
                        "updatedAt": "2026-12-28T00:00:00.000Z",
                    },
                }
            }
        }
    )
    result = phase2_connector.handle_tools_call(
        name="linear.issue.set_status",
        arguments={"id": "ENG-9", "stateId": "state-done"},
        meta=amw_meta,
    )
    assert result.is_error is False
    assert recording_transport.calls[1].variables == {
        "id": "ENG-9",
        "input": {"stateId": "state-done"},
    }


def test_default_transport_refuses_live_network() -> None:
    from amw_linear.allowlist import AllowlistConfig
    from amw_linear.graphql import build_issue_lookup

    connector = LinearConnector(
        allowlist=AllowlistConfig(allowed_team_ids=frozenset({ALLOWED_TEAM})),
        dedupe_secret=DEDUPE_SECRET,
        transport=ForbiddenLiveTransport(),
    )
    with pytest.raises(RuntimeError, match="live Linear GraphQL transport is disabled"):
        connector.transport.execute(build_issue_lookup("ENG-1"))


def test_list_tools_phase1(phase1_connector: LinearConnector) -> None:
    tools = phase1_connector.list_tool_definitions()
    assert {tool["name"] for tool in tools} == {
        "linear.issue.create",
        "linear.issue.update",
    }
    for tool in tools:
        assert tool["inputSchema"]["additionalProperties"] is False
