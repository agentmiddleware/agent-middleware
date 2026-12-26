"""Opt-in executable partner.echo tool for governed demo and pilot calls.

When ``ENABLE_PARTNER_ECHO_TOOL=true``, registers ``partner.echo`` as a
local MCP tool that returns the caller's message unchanged. The tool is
the in-process twin of the isolated pilot server in ``app.partner_mcp``:
same tool name, same input, same output shape, no persistence and no
external side effects.

The separate server stays the reference deployment for a real partner
endpoint. This local registration exists for deployments that cannot
spend their single governed-upstream slot (``MCP_UPSTREAM_*``) on the
pilot server, such as a gateway whose upstream slot already serves a
multi-tool catalog. Without a registration, governed invokes of
``partner.echo`` fail with Tool not found even under a valid permit,
which breaks demo permits and the homepage live-demo panel.

Default is off so production discovery stays empty of the echo tool
unless ops explicitly enables the flag. This is independent of
``ENABLE_PROOF_SURFACES`` and the dogfood tools.
"""

from __future__ import annotations

import logging
from threading import Lock
from typing import Any

from pydantic import BaseModel, Field

from ..schemas.billing import ServiceCategory
from .service_registry import get_service_registry

logger = logging.getLogger(__name__)

PARTNER_ECHO_TOOL_ID = "partner.echo"
PARTNER_ECHO_TOOL_NAME = "Partner Echo"
PARTNER_ECHO_CREDITS_PER_UNIT = 1.0
# Matches the isolated pilot server's EchoMessage bound in app.partner_mcp.
PARTNER_ECHO_MAX_MESSAGE_CHARS = 4_096

_registered = False
_registration_lock = Lock()


class PartnerEchoInput(BaseModel):
    """Advertised input of the partner echo tool.

    The length limit is declared here so an oversized message is refused
    as a client error before any debit, matching the pilot server.
    """

    message: str = Field(
        max_length=PARTNER_ECHO_MAX_MESSAGE_CHARS,
        description="Message to echo back unchanged.",
    )


def _echo(message: str) -> dict[str, Any]:
    """Return the message unchanged (stateless, no side effects).

    The output shape matches the isolated pilot server: the echoed
    message plus the invocation metadata slots. A local callable does
    not receive the MCP request metadata the pilot server forwards, so
    the metadata fields are null here; the gateway receipt carries the
    invocation and idempotency identity for governed calls.
    """
    if not isinstance(message, str):
        raise ValueError("message must be a string")
    if len(message) > PARTNER_ECHO_MAX_MESSAGE_CHARS:
        raise ValueError(
            f"message exceeds max length of {PARTNER_ECHO_MAX_MESSAGE_CHARS} characters"
        )
    return {"echo": message, "invocation_id": None, "idempotency_key": None}


def register_partner_echo_tool() -> None:
    """Register the executable partner echo tool in the local MCP registry."""
    global _registered
    if _registered:
        return

    with _registration_lock:
        if _registered:
            return
        registry = get_service_registry()
        registry.register_local(
            service_id=PARTNER_ECHO_TOOL_ID,
            name=PARTNER_ECHO_TOOL_NAME,
            description=(
                "Stateless echo for governed upstream forwarding verification; "
                "it performs no persistence or external side effects. "
                "Opt-in via ENABLE_PARTNER_ECHO_TOOL."
            ),
            category=ServiceCategory.AGENT_COMMS,
            func=_echo,
            input_model=PartnerEchoInput,
            credits_per_unit=PARTNER_ECHO_CREDITS_PER_UNIT,
            unit_name="call",
            require_permit=True,
        )
        _registered = True
        logger.info("Registered partner echo MCP tool: %s", PARTNER_ECHO_TOOL_ID)


def is_partner_echo_local_registration(
    record: dict[str, Any] | None, func: Any
) -> bool:
    """Whether ``record`` is this module's opt-in local registration.

    The dedicated upstream demo and arbitrary local executors can occupy
    the same public ID, so readiness must tell this specific registration
    apart: the callable this module registers, or its exact advertised
    shape (permit-required ``Partner Echo``).
    """
    if record is None:
        return False
    return bool(
        record.get("service_id") == PARTNER_ECHO_TOOL_ID
        and record.get("execution_backend") == "local"
        and (
            func is _echo
            or (
                record.get("name") == PARTNER_ECHO_TOOL_NAME
                and record.get("require_permit") is True
            )
        )
    )


def unregister_partner_echo_tool() -> None:
    """Remove the partner echo tool from the local registry."""
    global _registered
    registry = get_service_registry()
    with _registration_lock:
        registry.unregister_local(PARTNER_ECHO_TOOL_ID)
        _registered = False


def sync_partner_echo_tool_registration() -> None:
    """Register or unregister the partner echo tool to match ENABLE_PARTNER_ECHO_TOOL.

    When the flag is off, only remove the tool if *this* module registered
    it. Tests may register the same id independently; discovery sync must
    not delete those registrations.
    """
    from ..core.config import get_settings

    settings = get_settings()

    if settings.ENABLE_PARTNER_ECHO_TOOL:
        # Dedicated demo echo takes precedence: when MCP_DEMO_ECHO_ENABLED
        # is on, the upstream registration in register_configured_upstream_mcp
        # must own partner.echo, so the local tool must not occupy it first.
        if settings.MCP_DEMO_ECHO_ENABLED:
            if _registered:
                unregister_partner_echo_tool()
            logger.info(
                "Skipping partner echo local registration: "
                "MCP_DEMO_ECHO_ENABLED dedicated demo echo takes precedence "
                "over ENABLE_PARTNER_ECHO_TOOL for %s",
                PARTNER_ECHO_TOOL_ID,
            )
            return
        # Single-tool upstream would register partner.echo itself. Detect
        # that before the local registration can shadow it, with a message
        # naming the conflicting settings (the upstream conflict guard in
        # register_configured_upstream_mcp stays as the backstop).
        if (
            settings.MCP_UPSTREAM_ENABLED
            and not settings.MCP_UPSTREAM_MULTI_TOOL_ENABLED
            and settings.MCP_UPSTREAM_PUBLIC_TOOL_ID == PARTNER_ECHO_TOOL_ID
        ):
            from .upstream_mcp import UpstreamMcpConfigurationError

            raise UpstreamMcpConfigurationError(
                "ENABLE_PARTNER_ECHO_TOOL conflicts with "
                "MCP_UPSTREAM_PUBLIC_TOOL_ID=partner.echo when "
                "MCP_UPSTREAM_MULTI_TOOL_ENABLED=false: the single-tool "
                "upstream would register partner.echo itself, so the local "
                "ENABLE_PARTNER_ECHO_TOOL registration must not occupy it "
                "first. Disable ENABLE_PARTNER_ECHO_TOOL or change "
                "MCP_UPSTREAM_PUBLIC_TOOL_ID (or set "
                "MCP_UPSTREAM_MULTI_TOOL_ENABLED=true with a prefix)"
            )
        register_partner_echo_tool()
    elif _registered:
        unregister_partner_echo_tool()
