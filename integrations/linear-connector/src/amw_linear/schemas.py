"""JSON Schema loaders and Pydantic models for Linear governed-write tools."""

from __future__ import annotations

import json
from functools import lru_cache
from importlib import resources
from pathlib import Path
from typing import Any, Final, Literal

from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .errors import ForbiddenFieldError, SchemaValidationError

PHASE1_TOOLS: Final[frozenset[str]] = frozenset({"linear.issue.create", "linear.issue.update"})
PHASE2_TOOLS: Final[frozenset[str]] = frozenset(
    {"linear.comment.create", "linear.issue.set_status"}
)
TOOL_NAMES: Final[frozenset[str]] = PHASE1_TOOLS | PHASE2_TOOLS

_SCHEMA_FILE_BY_TOOL: Final[dict[str, str]] = {
    "linear.issue.create": "linear.issue.create.json",
    "linear.issue.update": "linear.issue.update.json",
    "linear.comment.create": "linear.comment.create.json",
    "linear.issue.set_status": "linear.issue.set_status.json",
}

_BLOCKED_EVERYWHERE: Final[frozenset[str]] = frozenset({"createAsUser", "displayIconUrl"})
_BLOCKED_ON_UPDATE: Final[frozenset[str]] = frozenset({"stateId", "teamId"})
_CLIENT_ID_FORBIDDEN: Final[frozenset[str]] = frozenset(
    {"linear.issue.create", "linear.comment.create"}
)


def _repo_schema_dir() -> Path | None:
    # Editable checkouts keep JSON schemas next to the package root.
    here = Path(__file__).resolve()
    candidate = here.parents[2] / "schemas"
    if candidate.is_dir():
        return candidate
    return None


@lru_cache(maxsize=8)
def load_json_schema(tool_name: str) -> dict[str, Any]:
    if tool_name not in _SCHEMA_FILE_BY_TOOL:
        raise SchemaValidationError(f"unknown tool: {tool_name}")
    filename = _SCHEMA_FILE_BY_TOOL[tool_name]
    repo_dir = _repo_schema_dir()
    if repo_dir is not None:
        path = repo_dir / filename
        return json.loads(path.read_text(encoding="utf-8"))
    # Wheel install: schemas are force-included under amw_linear/schemas.
    package_root = resources.files("amw_linear")
    schema_resource = package_root.joinpath("schemas", filename)
    return json.loads(schema_resource.read_text(encoding="utf-8"))


def _reject_blocked_fields(tool_name: str, arguments: dict[str, Any]) -> None:
    blocked = set(_BLOCKED_EVERYWHERE)
    if tool_name == "linear.issue.update":
        blocked |= _BLOCKED_ON_UPDATE
    if tool_name in _CLIENT_ID_FORBIDDEN:
        blocked.add("id")
    present = sorted(blocked.intersection(arguments))
    if present:
        raise ForbiddenFieldError(
            f"disallowed fields for {tool_name}: {present}",
            reason_code="linear_forbidden_field",
        )


def validate_tool_arguments(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Validate arguments against the tool JSON Schema and blocked-field rules.

    Returns a shallow copy of the validated argument dict.
    """
    if tool_name not in TOOL_NAMES:
        raise SchemaValidationError(f"unknown tool: {tool_name}")
    if not isinstance(arguments, dict):
        raise SchemaValidationError("arguments must be an object")
    _reject_blocked_fields(tool_name, arguments)
    schema = load_json_schema(tool_name)
    validator = Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(arguments), key=lambda e: list(e.path))
    if errors:
        messages = "; ".join(error.message for error in errors[:5])
        raise SchemaValidationError(f"schema validation failed: {messages}")
    # Also round-trip through the matching Pydantic model for typed consumers.
    model = _MODEL_BY_TOOL[tool_name]
    parsed = model.model_validate(arguments)
    # Keep explicitly-null clears (assigneeId/projectId/dueDate) while dropping
    # fields the caller never sent, so updates do not wipe unset columns.
    return parsed.model_dump(exclude_unset=True, by_alias=True)


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class IssueCreateInput(_StrictModel):
    team_id: str = Field(alias="teamId", min_length=1)
    title: str = Field(min_length=1, max_length=512)
    description: str | None = Field(default=None, max_length=50000)
    assignee_id: str | None = Field(default=None, alias="assigneeId")
    priority: Literal[0, 1, 2, 3, 4] | None = None
    label_ids: list[str] | None = Field(default=None, alias="labelIds", max_length=50)
    project_id: str | None = Field(default=None, alias="projectId")
    state_id: str | None = Field(default=None, alias="stateId")
    parent_id: str | None = Field(default=None, alias="parentId")
    due_date: str | None = Field(default=None, alias="dueDate")

    @field_validator("due_date")
    @classmethod
    def _due_date_yyyy_mm_dd(cls, value: str | None) -> str | None:
        if value is None:
            return value
        if len(value) != 10 or value[4] != "-" or value[7] != "-":
            raise ValueError("dueDate must match YYYY-MM-DD")
        return value

    @field_validator("label_ids")
    @classmethod
    def _unique_labels(cls, value: list[str] | None) -> list[str] | None:
        if value is not None and len(value) != len(set(value)):
            raise ValueError("labelIds must be unique")
        return value


class IssueUpdateInput(_StrictModel):
    id: str = Field(min_length=1)
    title: str | None = Field(default=None, min_length=1, max_length=512)
    description: str | None = Field(default=None, max_length=50000)
    assignee_id: str | None = Field(default=None, alias="assigneeId")
    priority: Literal[0, 1, 2, 3, 4] | None = None
    label_ids: list[str] | None = Field(default=None, alias="labelIds", max_length=50)
    project_id: str | None = Field(default=None, alias="projectId")
    due_date: str | None = Field(default=None, alias="dueDate")

    @model_validator(mode="after")
    def _at_least_one_update(self) -> IssueUpdateInput:
        updatable = (
            self.title,
            self.description,
            self.assignee_id,
            self.priority,
            self.label_ids,
            self.project_id,
            self.due_date,
        )
        # assignee_id/project_id/due_date may be explicitly null; treat presence
        # via model_fields_set so null clears still count as an update.
        if not any(
            name in self.model_fields_set
            for name in (
                "title",
                "description",
                "assignee_id",
                "priority",
                "label_ids",
                "project_id",
                "due_date",
            )
        ):
            raise ValueError("at least one updatable field is required")
        _ = updatable
        return self

    @field_validator("label_ids")
    @classmethod
    def _unique_labels(cls, value: list[str] | None) -> list[str] | None:
        if value is not None and len(value) != len(set(value)):
            raise ValueError("labelIds must be unique")
        return value


class CommentCreateInput(_StrictModel):
    issue_id: str = Field(alias="issueId", min_length=1)
    body: str = Field(min_length=1, max_length=50000)
    parent_id: str | None = Field(default=None, alias="parentId")


class IssueSetStatusInput(_StrictModel):
    id: str = Field(min_length=1)
    state_id: str = Field(alias="stateId", min_length=1)


_MODEL_BY_TOOL: Final[dict[str, type[BaseModel]]] = {
    "linear.issue.create": IssueCreateInput,
    "linear.issue.update": IssueUpdateInput,
    "linear.comment.create": CommentCreateInput,
    "linear.issue.set_status": IssueSetStatusInput,
}
