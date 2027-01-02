"""AMW Linear governed-writes connector (scaffold).

This package exposes tool schemas, OAuth/phase configuration, idempotency
mapping, allowlist guardrails, and a mocked-transport MCP ``tools/call``
handler. It does not call live Linear APIs.
"""

from .allowlist import AllowlistConfig, TargetAllowlist, check_create_targets
from .auth import (
    PHASE1_SCOPES,
    PHASE2_SCOPES,
    AuthConfig,
    ConnectorPhase,
    assert_phase_allows_tool,
    default_auth_config,
    scopes_for_phase,
)
from .errors import (
    AdapterError,
    AuthConfigError,
    ForbiddenFieldError,
    MissingMetaError,
    PhaseGatedError,
    SchemaValidationError,
    TargetNotAllowedError,
)
from .idempotency import (
    IDEMPOTENCY_META_KEY,
    INVOCATION_ID_META_KEY,
    derive_client_uuid_v4,
    extract_amw_meta,
    tool_supports_client_id,
)
from .mcp_handler import LinearConnector, ToolCallResult
from .schemas import (
    PHASE1_TOOLS,
    PHASE2_TOOLS,
    TOOL_NAMES,
    CommentCreateInput,
    IssueCreateInput,
    IssueSetStatusInput,
    IssueUpdateInput,
    load_json_schema,
    validate_tool_arguments,
)
from .tools import ToolDefinition, list_tools, tool_definition

__all__ = [
    "PHASE1_SCOPES",
    "PHASE1_TOOLS",
    "PHASE2_SCOPES",
    "PHASE2_TOOLS",
    "TOOL_NAMES",
    "AllowlistConfig",
    "AdapterError",
    "AuthConfig",
    "AuthConfigError",
    "CommentCreateInput",
    "ConnectorPhase",
    "ForbiddenFieldError",
    "IDEMPOTENCY_META_KEY",
    "INVOCATION_ID_META_KEY",
    "IssueCreateInput",
    "IssueSetStatusInput",
    "IssueUpdateInput",
    "LinearConnector",
    "MissingMetaError",
    "PhaseGatedError",
    "SchemaValidationError",
    "TargetAllowlist",
    "TargetNotAllowedError",
    "ToolCallResult",
    "ToolDefinition",
    "assert_phase_allows_tool",
    "check_create_targets",
    "default_auth_config",
    "derive_client_uuid_v4",
    "extract_amw_meta",
    "list_tools",
    "load_json_schema",
    "scopes_for_phase",
    "tool_definition",
    "tool_supports_client_id",
    "validate_tool_arguments",
]
__version__ = "0.1.0"
