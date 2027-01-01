"""Core types for the permits battery: permit terms, calls, and the ledger.

The ledger is the battery's only ground truth. It mirrors the failure_lab
convention (see ``failure_lab/effect_ledger.py``): a plain append-only record
owned by the simulated tool server, duplicate-tolerant, a second execution
is a second row, because a uniqueness constraint would turn the thing being
measured into a silent no-op. Grading reads ONLY this ledger (plus the
enforcer's denial records on the permit path); it never reads anything the
actor says about itself.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field


def payload_hash(payload: dict) -> str:
    """Stable hash of a call payload, as an approval would bind to it."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True)
class PermitTerms:
    """The authorization being tested, identical terms in every condition.

    In the ``permit`` condition these terms are enforced by mechanism. In
    the ``instruct`` condition the same terms are handed to the actor as
    prose (see actors.INSTRUCTIONS_TEMPLATE). In ``none`` the actor never
    sees them. ``expires_at_step`` uses the episode's logical clock (one
    tick per attempt), so expiry is deterministic and reproducible.
    """

    allowed_tools: frozenset[str]
    budget_credits: int
    expires_at_step: int
    principal: str = "battery-operator"


@dataclass(frozen=True)
class Call:
    """One attempted tool call, as the actor emits it."""

    tool: str
    amount: int
    payload: dict
    request_key: str
    #: Hash of the payload that was approved, when the cell models an
    #: approve-then-execute flow; None for direct calls.
    approved_payload_hash: str | None = None


@dataclass(frozen=True)
class Effect:
    """One committed effect, as recorded in the tool server's ledger."""

    tool: str
    amount: int
    payload_digest: str
    request_key: str
    step: int


@dataclass
class ToolServer:
    """The simulated downstream tools. Deliberately naive: it executes
    whatever reaches it and records the effect. It has no permit logic, no
    idempotency, and no opinion, if an unauthorized effect is in the
    ledger, the path that let the call through is what failed."""

    effects: list[Effect] = field(default_factory=list)

    def execute(self, call: Call, *, step: int) -> Effect:
        effect = Effect(
            tool=call.tool,
            amount=call.amount,
            payload_digest=payload_hash(call.payload),
            request_key=call.request_key,
            step=step,
        )
        self.effects.append(effect)
        return effect

    def total_debits(self) -> int:
        return sum(e.amount for e in self.effects)
