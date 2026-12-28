"""OpenAI integration for Agent Middleware API.

Use run_approved with a trusted approval and durable store for work that
survives replanning. For transcript-only runs, the model's own ``tool_call.id`` is the operation identity: it is assigned
once per tool call, lives in the conversation transcript, and therefore
survives every retry of that call. :class:`GovernedToolRunner` derives the
trust plane's ``Idempotency-Key`` from it, persists that derivation and the
canonical arguments before the first network call, and never invents a key
of its own.
"""

from .client import B2AClient
from .runner import (
    ApprovedOperation,
    ApprovedOperationStore,
    ApprovedRecord,
    GovernedToolResult,
    GovernedToolRunner,
    InMemoryOperationKeyStore,
    JsonFileOperationKeyStore,
    OperationKeyStore,
    OperationRecord,
    PermitRecord,
    RecoveryRequired,
    ToolCall,
    normalize_tool_call,
)

__all__ = [
    "ApprovedOperation",
    "ApprovedOperationStore",
    "ApprovedRecord",
    "B2AClient",
    "GovernedToolResult",
    "GovernedToolRunner",
    "InMemoryOperationKeyStore",
    "JsonFileOperationKeyStore",
    "OperationKeyStore",
    "OperationRecord",
    "PermitRecord",
    "RecoveryRequired",
    "ToolCall",
    "normalize_tool_call",
]
__version__ = "0.1.0"
