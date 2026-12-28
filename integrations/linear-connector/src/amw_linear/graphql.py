"""GraphQL mutation builders for Linear governed writes (no network I/O)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

ISSUE_CREATE_MUTATION = """
mutation AmwIssueCreate($input: IssueCreateInput!) {
  issueCreate(input: $input) {
    success
    issue { id identifier url title team { id } project { id } state { id name type } }
  }
}
""".strip()

ISSUE_UPDATE_MUTATION = """
mutation AmwIssueUpdate($id: String!, $input: IssueUpdateInput!) {
  issueUpdate(id: $id, input: $input) {
    success
    issue { id identifier url title team { id } project { id } state { id name type } updatedAt }
  }
}
""".strip()

COMMENT_CREATE_MUTATION = """
mutation AmwCommentCreate($input: CommentCreateInput!) {
  commentCreate(input: $input) {
    success
    comment { id url issue { id identifier team { id } } }
  }
}
""".strip()

ISSUE_SET_STATUS_MUTATION = """
mutation AmwIssueSetStatus($id: String!, $input: IssueUpdateInput!) {
  issueUpdate(id: $id, input: $input) {
    success
    issue { id identifier url state { id name type } updatedAt }
  }
}
""".strip()

ISSUE_LOOKUP_QUERY = """
query AmwIssueLookup($id: String!) {
  issue(id: $id) {
    id
    identifier
    team { id }
    project { id }
  }
}
""".strip()


@dataclass(frozen=True, slots=True)
class GraphQLRequest:
    query: str
    variables: dict[str, Any]
    operation_name: str


def _strip_none(payload: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in payload.items() if value is not None}


def build_issue_create(
    arguments: Mapping[str, Any],
    *,
    client_id: str,
) -> GraphQLRequest:
    input_payload = _strip_none(dict(arguments))
    input_payload["id"] = client_id
    return GraphQLRequest(
        query=ISSUE_CREATE_MUTATION,
        variables={"input": input_payload},
        operation_name="AmwIssueCreate",
    )


def build_issue_update(arguments: Mapping[str, Any]) -> GraphQLRequest:
    payload = dict(arguments)
    issue_id = payload.pop("id")
    return GraphQLRequest(
        query=ISSUE_UPDATE_MUTATION,
        variables={"id": issue_id, "input": payload},
        operation_name="AmwIssueUpdate",
    )


def build_comment_create(
    arguments: Mapping[str, Any],
    *,
    client_id: str,
) -> GraphQLRequest:
    input_payload = _strip_none(dict(arguments))
    input_payload["id"] = client_id
    return GraphQLRequest(
        query=COMMENT_CREATE_MUTATION,
        variables={"input": input_payload},
        operation_name="AmwCommentCreate",
    )


def build_issue_set_status(arguments: Mapping[str, Any]) -> GraphQLRequest:
    return GraphQLRequest(
        query=ISSUE_SET_STATUS_MUTATION,
        variables={
            "id": arguments["id"],
            "input": {"stateId": arguments["stateId"]},
        },
        operation_name="AmwIssueSetStatus",
    )


def build_issue_lookup(issue_id: str) -> GraphQLRequest:
    return GraphQLRequest(
        query=ISSUE_LOOKUP_QUERY,
        variables={"id": issue_id},
        operation_name="AmwIssueLookup",
    )


def build_mutation(
    tool_name: str,
    arguments: Mapping[str, Any],
    *,
    client_id: str | None = None,
) -> GraphQLRequest:
    if tool_name == "linear.issue.create":
        if not client_id:
            raise ValueError("client_id required for linear.issue.create")
        return build_issue_create(arguments, client_id=client_id)
    if tool_name == "linear.issue.update":
        return build_issue_update(arguments)
    if tool_name == "linear.comment.create":
        if not client_id:
            raise ValueError("client_id required for linear.comment.create")
        return build_comment_create(arguments, client_id=client_id)
    if tool_name == "linear.issue.set_status":
        return build_issue_set_status(arguments)
    raise ValueError(f"unknown tool: {tool_name}")
