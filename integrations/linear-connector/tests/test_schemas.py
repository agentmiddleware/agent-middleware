"""Schema validation for all four Linear tools (valid and invalid payloads)."""

from __future__ import annotations

import pytest

from amw_linear.errors import ForbiddenFieldError, SchemaValidationError
from amw_linear.schemas import load_json_schema, validate_tool_arguments
from tests.helpers import ALLOWED_PROJECT, ALLOWED_TEAM


@pytest.mark.parametrize(
    "tool_name",
    [
        "linear.issue.create",
        "linear.issue.update",
        "linear.comment.create",
        "linear.issue.set_status",
    ],
)
def test_json_schemas_load_and_forbid_additional_properties(tool_name: str) -> None:
    schema = load_json_schema(tool_name)
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False


def test_issue_create_valid() -> None:
    result = validate_tool_arguments(
        "linear.issue.create",
        {
            "teamId": ALLOWED_TEAM,
            "title": "Ship connector scaffold",
            "priority": 2,
            "projectId": ALLOWED_PROJECT,
            "dueDate": "2026-12-31",
        },
    )
    assert result["teamId"] == ALLOWED_TEAM
    assert result["title"] == "Ship connector scaffold"
    assert "id" not in result


def test_issue_create_rejects_client_id() -> None:
    with pytest.raises(ForbiddenFieldError, match="disallowed fields"):
        validate_tool_arguments(
            "linear.issue.create",
            {
                "teamId": ALLOWED_TEAM,
                "title": "nope",
                "id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            },
        )


def test_issue_create_rejects_create_as_user() -> None:
    with pytest.raises(ForbiddenFieldError, match="createAsUser"):
        validate_tool_arguments(
            "linear.issue.create",
            {
                "teamId": ALLOWED_TEAM,
                "title": "nope",
                "createAsUser": "user-1",
            },
        )


def test_issue_create_requires_title() -> None:
    with pytest.raises(SchemaValidationError):
        validate_tool_arguments(
            "linear.issue.create",
            {"teamId": ALLOWED_TEAM},
        )


def test_issue_update_valid() -> None:
    result = validate_tool_arguments(
        "linear.issue.update",
        {"id": "ENG-1", "title": "Retitled"},
    )
    assert result == {"id": "ENG-1", "title": "Retitled"}


def test_issue_update_allows_null_assignee() -> None:
    result = validate_tool_arguments(
        "linear.issue.update",
        {"id": "ENG-1", "assigneeId": None},
    )
    assert result["assigneeId"] is None


def test_issue_update_rejects_state_id() -> None:
    with pytest.raises(ForbiddenFieldError, match="stateId"):
        validate_tool_arguments(
            "linear.issue.update",
            {"id": "ENG-1", "stateId": "state-1"},
        )


def test_issue_update_rejects_team_id() -> None:
    with pytest.raises(ForbiddenFieldError, match="teamId"):
        validate_tool_arguments(
            "linear.issue.update",
            {"id": "ENG-1", "teamId": ALLOWED_TEAM},
        )


def test_issue_update_requires_at_least_one_field() -> None:
    with pytest.raises(SchemaValidationError):
        validate_tool_arguments("linear.issue.update", {"id": "ENG-1"})


def test_comment_create_valid() -> None:
    result = validate_tool_arguments(
        "linear.comment.create",
        {"issueId": "ENG-1", "body": "Looks good"},
    )
    assert result["body"] == "Looks good"


def test_comment_create_rejects_client_id() -> None:
    with pytest.raises(ForbiddenFieldError, match="disallowed fields"):
        validate_tool_arguments(
            "linear.comment.create",
            {
                "issueId": "ENG-1",
                "body": "x",
                "id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
            },
        )


def test_comment_create_rejects_display_icon() -> None:
    with pytest.raises(ForbiddenFieldError, match="displayIconUrl"):
        validate_tool_arguments(
            "linear.comment.create",
            {
                "issueId": "ENG-1",
                "body": "x",
                "displayIconUrl": "https://example.invalid/icon.png",
            },
        )


def test_set_status_valid() -> None:
    result = validate_tool_arguments(
        "linear.issue.set_status",
        {"id": "ENG-1", "stateId": "state-done"},
    )
    assert result["stateId"] == "state-done"


def test_set_status_rejects_extra_fields() -> None:
    with pytest.raises(SchemaValidationError):
        validate_tool_arguments(
            "linear.issue.set_status",
            {"id": "ENG-1", "stateId": "state-done", "title": "nope"},
        )


def test_unknown_tool() -> None:
    with pytest.raises(SchemaValidationError, match="unknown tool"):
        validate_tool_arguments("linear.issue.delete", {"id": "ENG-1"})
