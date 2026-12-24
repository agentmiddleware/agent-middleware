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
        register_partner_echo_tool()
    elif _registered:
        unregister_partner_echo_tool()
