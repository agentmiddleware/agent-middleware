"""Record early MCP refusals without inspecting bodies or retaining credentials."""

import logging
from contextvars import ContextVar
from dataclasses import dataclass

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import get_settings

logger = logging.getLogger(__name__)


@dataclass
class InvocationAudit:
    # A mutable, request-local record also works with child tasks used by MCP.
    wallet_id: str | None = None
    key_id: str | None = None
    request_hash: str | None = None
    refused: bool = False
    recorded: bool = False


invocation_audit: ContextVar[InvocationAudit | None] = ContextVar(
    "invocation_audit", default=None
)


def note_refusal() -> None:
    if audit := invocation_audit.get():
        audit.refused = True


class RefusalAuditMiddleware:
    """Fill the gap before the governed pipeline writes a signed audit event."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or not (
                path in {"/mcp", "/mcp/messages"}
                or path.startswith("/mcp/tools/")
                and path.endswith("/invoke")
            )
            or not get_settings().TRANSPARENCY_ENABLED
        ):
            await self.app(scope, receive, send)
            return

        audit = InvocationAudit()
        token = invocation_audit.set(audit)

        async def send_audited(message: Message) -> None:
            if message["type"] == "http.response.start":
                if 400 <= message["status"] < 500:
                    audit.refused = True
            elif (
                message["type"] == "http.response.body"
                and audit.refused
                and not audit.recorded
            ):
                from app.services.audit_log import record_audit_event

                audit.recorded = True
                try:
                    await record_audit_event(
                        event="mcp.refusal",
                        wallet_id=audit.wallet_id,
                        key_id=audit.key_id,
                        endpoint=path
                        if path in {"/mcp", "/mcp/messages"}
                        else "/mcp/tools/{service_id}/invoke",
                        ok=False,
                        error="tool_call_refused",
                        metadata={"request_hash": audit.request_hash},
                    )
                except Exception as exc:
                    # The transport decision already exists. Never change a
                    # response into a retry signal on an audit outage.
                    logger.error(
                        "MCP refusal audit unavailable (%s)", type(exc).__name__
                    )
            await send(message)

        try:
            await self.app(scope, receive, send_audited)
        finally:
            invocation_audit.reset(token)
