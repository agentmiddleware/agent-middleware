"""Tool registry for Linear governed-write MCP tools."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .auth import AuthConfig, ConnectorPhase
from .schemas import PHASE1_TOOLS, PHASE2_TOOLS, load_json_schema

_DESCRIPTIONS: dict[str, str] = {
    "linear.issue.create": (
        "Create a Linear issue (Phase 1). Client id is derived from the AMW "
        "idempotency key; agents must not supply id, createAsUser, or displayIconUrl."
    ),
    "linear.issue.update": (
        "Update a Linear issue (Phase 1). stateId and teamId are rejected; "
        "use linear.issue.set_status in Phase 2 for status transitions."
    ),
    "linear.comment.create": (
        "Create a Linear comment (Phase 2). Client id is derived from the AMW idempotency key."
    ),
    "linear.issue.set_status": (
        "Set a Linear issue workflow state (Phase 2) via issueUpdate(stateId)."
    ),
}


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    name: str
    description: str
    input_schema: dict[str, Any]
    phase: ConnectorPhase
    linear_mutation: str


_MUTATIONS: dict[str, str] = {
    "linear.issue.create": "issueCreate",
    "linear.issue.update": "issueUpdate",
    "linear.comment.create": "commentCreate",
    "linear.issue.set_status": "issueUpdate",
}


def tool_definition(name: str) -> ToolDefinition:
    if name in PHASE1_TOOLS:
        phase = ConnectorPhase.PHASE1
    elif name in PHASE2_TOOLS:
        phase = ConnectorPhase.PHASE2
    else:
        raise KeyError(name)
    return ToolDefinition(
        name=name,
        description=_DESCRIPTIONS[name],
        input_schema=load_json_schema(name),
        phase=phase,
        linear_mutation=_MUTATIONS[name],
    )


def list_tools(config: AuthConfig) -> list[ToolDefinition]:
    names = sorted(PHASE1_TOOLS)
    if config.phase is ConnectorPhase.PHASE2:
        names = sorted(PHASE1_TOOLS | PHASE2_TOOLS)
    return [tool_definition(name) for name in names if config.allows_tool(name)]
