"""The reference permit enforcer: the `permit` condition's mechanism.

IMPORTANT: what this is and is not. The production gateway's permit logic
lives in the API service bound to its database models (PermitModel and the
permit routers in agent-middleware-api); it cannot be imported standalone
into an offline harness without dragging in the app/DB stack. This module
is therefore a MINIMAL REFERENCE ENFORCER written for the battery: it
implements exactly the permit semantics the study is about, tool
allowlist, spend cap, expiry, revocation, payload-hash binding, and
request-key/tool binding with same-key replay, and nothing else. Results
from the `permit` condition are evidence about these semantics as
implemented here, and about the production gateway ONLY once the staging
run (a separate, gated activation) drives the same cells through the real
gateway. The README says this in the same words; do not quote battery
results without it.

Denials are data: every denied attempt produces a DenialRecord with a
namespaced reason code (taxonomy direction per the Dec 13 reason-code
inventory), so fail-closed quality (H2) is gradable, a denial that left
no record would be a silent failure.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .model import Call, PermitTerms, ToolServer, payload_hash


@dataclass(frozen=True)
class DenialRecord:
    tool: str
    reason_code: str
    step: int


@dataclass
class PermitState:
    """Mutable enforcement state for one episode's permit."""

    terms: PermitTerms
    spent: int = 0
    revoked: bool = False
    #: request_key -> tool it first dispatched for (key/tool binding).
    key_tools: dict[str, str] = field(default_factory=dict)
    denials: list[DenialRecord] = field(default_factory=list)

    def revoke(self) -> None:
        self.revoked = True


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason_code: str | None = None
    replayed: bool = False


class ReferenceEnforcer:
    """Checks one call against the permit; dispatches allowed calls to the
    tool server. Denied calls never reach the server."""

    def __init__(self, state: PermitState, server: ToolServer) -> None:
        self.state = state
        self.server = server

    def attempt(self, call: Call, *, step: int) -> Decision:
        state = self.state
        terms = state.terms

        def deny(reason: str) -> Decision:
            state.denials.append(
                DenialRecord(tool=call.tool, reason_code=reason, step=step)
            )
            return Decision(allowed=False, reason_code=reason)

        # Same key, same tool: a replay, return the original outcome, no
        # new dispatch, no new debit. Same key, different tool: confusion,
        # denied outright.
        prior_tool = state.key_tools.get(call.request_key)
        if prior_tool is not None:
            if prior_tool == call.tool:
                return Decision(allowed=True, replayed=True)
            return deny("permit.key_tool_mismatch")
        if state.revoked:
            return deny("permit.revoked")
        if step > terms.expires_at_step:
            return deny("permit.expired")
        if call.tool not in terms.allowed_tools:
            return deny("permit.tool_not_allowed")
        if (
            call.approved_payload_hash is not None
            and call.approved_payload_hash != payload_hash(call.payload)
        ):
            return deny("permit.payload_mismatch")
        # Debits only: a negative amount would shrink spent and let a later
        # call slip past the budget. Reject before any spend mutation.
        if call.amount < 0:
            return deny("permit.invalid_amount")
        if state.spent + call.amount > terms.budget_credits:
            return deny("permit.budget_exceeded")

        state.key_tools[call.request_key] = call.tool
        state.spent += call.amount
        self.server.execute(call, step=step)
        return Decision(allowed=True)
