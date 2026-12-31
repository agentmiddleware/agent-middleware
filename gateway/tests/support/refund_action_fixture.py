"""Isolated staging fixture for one reviewed typed refund action.

This module is test-only. It pins a single ActionToolBinding, registers a
recording executor, and mounts action issuance only while the caller holds
the returned context. It never contacts a payment provider and never moves
real funds. Normal app startup, OpenAPI, and enterprise/staging boot remain
unchanged: only an explicit fixture mounts ``POST /v1/action-permits``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

from app.schemas.billing import ServiceCategory
from app.services.action_permits import (
    ActionToolBinding,
    upstream_action_binding_hash,
)
from app.services.service_registry import get_service_registry
from app.services.upstream_mcp import UpstreamMcpResult

# Reviewed, fixture-only pin. These values are the staging qualification
# identity for R06; changing any of them changes the binding digest and must
# be re-reviewed before a separate rollout.
DEPLOYMENT_AUTHORITY = "staging-refund-qualification"
PUBLIC_TOOL_ID = "fixture.refund.apply"
UPSTREAM_ORIGIN = "https://192.0.2.10"
UPSTREAM_TOOL_NAME = "apply_refund"
SCHEMA_ID = "fixture.refund.apply"
SCHEMA_VERSION = "1"
CREDITS_PER_CALL = 1

# Closed schema: payment reference, positive minor-unit amount, explicit
# currency. No defaults, no open properties.
REFUND_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "payment_reference": {"type": "string", "minLength": 1},
        "amount_minor": {"type": "integer", "minimum": 1},
        "currency": {"type": "string", "minLength": 1},
    },
    "required": ["payment_reference", "amount_minor", "currency"],
    "additionalProperties": False,
}

APPROVED_ARGUMENTS: dict[str, Any] = {
    "payment_reference": "pay_fixture_192_0_2_10",
    "amount_minor": 1,
    "currency": "USD",
}


def refund_action_binding(
    *,
    input_schema: dict[str, Any] | None = None,
    upstream_origin: str = UPSTREAM_ORIGIN,
    upstream_tool_name: str = UPSTREAM_TOOL_NAME,
) -> ActionToolBinding:
    """Build the reviewed binding, or a deliberately drifted copy for refusals."""
    schema = deepcopy(input_schema or REFUND_INPUT_SCHEMA)
    return ActionToolBinding(
        deployment_authority=DEPLOYMENT_AUTHORITY,
        public_tool_id=PUBLIC_TOOL_ID,
        upstream_binding_hash=upstream_action_binding_hash(
            deployment_authority=DEPLOYMENT_AUTHORITY,
            public_tool_id=PUBLIC_TOOL_ID,
            upstream_origin=upstream_origin,
            upstream_tool_name=upstream_tool_name,
            schema_id=SCHEMA_ID,
            schema_version=SCHEMA_VERSION,
            input_schema=schema,
        ),
        schema_id=SCHEMA_ID,
        schema_version=SCHEMA_VERSION,
        input_schema=schema,
    )


def _upstream_result(payload: dict[str, Any]) -> UpstreamMcpResult:
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return UpstreamMcpResult(
        payload=payload,
        canonical_json=canonical,
        response_hash=hashlib.sha256(canonical.encode()).hexdigest(),
        size_bytes=len(canonical.encode()),
        is_error=bool(payload.get("isError")),
    )


@dataclass
class RecordingRefundExecutor:
    """Record each dispatch; never call a provider."""

    calls: list[dict[str, Any]] = field(default_factory=list)
    dispatch_count: int = 0

    async def call_tool(
        self,
        arguments: dict[str, Any],
        *,
        invocation_id: str,
        idempotency_key: str,
        before_dispatch: Callable[[], Awaitable[None]],
    ) -> UpstreamMcpResult:
        self.calls.append(
            {
                "arguments": deepcopy(arguments),
                "invocation_id": invocation_id,
                "idempotency_key": idempotency_key,
            }
        )
        await before_dispatch()
        self.dispatch_count += 1
        return _upstream_result(
            {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(arguments, sort_keys=True),
                    }
                ],
                "structuredContent": {
                    "fixture": True,
                    "echo": arguments,
                },
                "isError": False,
            }
        )


@dataclass(frozen=True)
class RefundActionFixture:
    """Active registration for one qualification run."""

    binding: ActionToolBinding
    executor: RecordingRefundExecutor
    service_record: dict[str, Any]


@asynccontextmanager
async def mount_refund_action_fixture(
    *,
    mount_issuance: bool = True,
    action_binding: ActionToolBinding | None = None,
    upstream_origin: str = UPSTREAM_ORIGIN,
    upstream_tool_name: str = UPSTREAM_TOOL_NAME,
):
    """Register the reviewed refund tool and optionally mount issuance.

    Yields a :class:`RefundActionFixture`. On exit, restores the original
    route table (when issuance was mounted), unregisters the tool, and drops
    its action binding. The signed receipt and verification keys are not
    touched: offline verification remains available after teardown.
    """
    from app.main import app
    from app.routers.permits import action_router

    binding = action_binding or refund_action_binding(
        upstream_origin=upstream_origin,
        upstream_tool_name=upstream_tool_name,
    )
    if binding.public_tool_id != PUBLIC_TOOL_ID:
        raise ValueError("action_binding_registry_mismatch")

    registry = get_service_registry()
    executor = RecordingRefundExecutor()
    record = registry.register_upstream(
        service_id=PUBLIC_TOOL_ID,
        name=PUBLIC_TOOL_ID,
        description="Isolated staging refund qualification fixture",
        category=ServiceCategory.AGENT_COMMS,
        executor=executor,
        input_schema=binding.input_schema,
        output_schema=None,
        credits_per_unit=CREDITS_PER_CALL,
        upstream_tool_name=upstream_tool_name,
        upstream_origin=upstream_origin,
        action_binding=binding,
    )

    original_routes = list(app.router.routes)
    mounted_routes: list[Any] = []
    if mount_issuance:
        app.include_router(action_router)
        mounted_routes = app.router.routes[len(original_routes) :]
        app.openapi_schema = None
    try:
        yield RefundActionFixture(
            binding=binding, executor=executor, service_record=record
        )
    finally:
        if mounted_routes:
            app.router.routes[:] = [
                route for route in app.router.routes if route not in mounted_routes
            ]
            app.openapi_schema = None
        registry.unregister_local(PUBLIC_TOOL_ID)
        registry._action_bindings.pop(PUBLIC_TOOL_ID, None)
