"""Opt-in bindings between signed grants, dispatches and provider observations."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.database import get_session_factory
from app.db.models import McpDispatchAttemptModel, PermitModel
from app.schemas.trust import PermitCreateRequest
from app.services.outcome_adapters import (
    CALENDAR_CONTRACT,
    STRIPE_CONTRACT,
    calendar_arguments,
    intended_effect,
)
from app.services.signing_keys import canonical_json, sha256_hex


class OperationBindingError(ValueError):
    reason = "operation_binding_invalid"

    def __init__(self) -> None:
        super().__init__(self.reason)


def _enabled(tool: str, contract: str | None) -> bool:
    settings = get_settings()
    if contract is None:
        return tool in settings.MCP_INTENT_POLICIES
    return (
        settings.OUTCOMES_ENABLED
        and contract in (CALENDAR_CONTRACT, STRIPE_CONTRACT)
        and (
            contract != CALENDAR_CONTRACT
            or settings.ENVIRONMENT.lower() in {"local", "dev", "development", "test"}
        )
        and settings.OUTCOME_TOOLS.get(tool) == contract
    )


def valid_operation_permit(request: PermitCreateRequest) -> bool:
    if not request.business_operation_id or len(request.allowed_tools) != 1:
        return False
    tool = request.allowed_tools[0]
    return (
        bool(tool)
        and not request.allow_identical_repeats
        and request.max_calls_per_tool in ({}, {tool: 1})
        and _enabled(tool, request.outcome_contract)
    )


def operation_projection(
    permit: PermitModel, tool: str, arguments: dict[str, Any] | None
) -> str | None:
    """Validate before consuming approvals and again inside atomic preparation."""
    operation = permit.business_operation_id
    contract = permit.outcome_contract
    if operation is None and contract is None:
        return None
    if not operation or not _enabled(tool, contract) or arguments is None:
        raise OperationBindingError()
    if contract is None:
        return None
    if contract == STRIPE_CONTRACT:
        # Only the upstream tool may stamp AMW's invocation ID. Provider
        # read-back projects the same effect and must still accept that stamp.
        metadata = arguments.get("metadata", {})
        if not isinstance(metadata, dict) or "amw_invocation_id" in metadata:
            raise OperationBindingError()
    try:
        projection = canonical_json(intended_effect(contract, arguments, operation))
        if len(projection.encode("utf-8")) > 16384:
            raise OperationBindingError()
        return projection
    except (TypeError, ValueError, OverflowError) as exc:
        raise OperationBindingError() from exc


def bind_attempt(
    attempt: McpDispatchAttemptModel,
    permit: PermitModel,
    arguments: dict[str, Any] | None,
) -> None:
    attempt.intended_effect_json = operation_projection(
        permit, attempt.public_tool_id, arguments
    )
    attempt.business_operation_id = permit.business_operation_id
    attempt.outcome_contract = permit.outcome_contract


def upstream_arguments(
    binding: PermitModel | McpDispatchAttemptModel, arguments: dict[str, Any]
) -> dict[str, Any]:
    """Compute the same provider arguments at admission and dispatch."""
    if (
        getattr(binding, "outcome_contract", None) == CALENDAR_CONTRACT
        and binding.business_operation_id
    ):
        return calendar_arguments(arguments, binding.business_operation_id)
    return arguments


def operation_commitments(attempt: McpDispatchAttemptModel) -> dict[str, str]:
    """Signed with the receipt, including after a crash and later reconciliation."""
    values = {
        name: value
        for name in (
            "business_operation_id",
            "outcome_contract",
            "intent_ref",
            "execution_ref",
        )
        if (value := getattr(attempt, name, None)) is not None
    }
    if (projection := getattr(attempt, "intended_effect_json", None)) is not None:
        values["intended_effect_digest"] = sha256_hex(json.loads(projection))
    return values


async def receipt_commitments(
    attempt_id: str, session: AsyncSession | None
) -> dict[str, str]:
    if session is None:
        async with get_session_factory()() as owned:
            return await receipt_commitments(attempt_id, owned)
    attempt = await session.get(McpDispatchAttemptModel, attempt_id)
    if attempt is None:
        raise OperationBindingError()
    return operation_commitments(attempt)
