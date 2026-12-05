"""Pure policy check used before create and before every dispatch.

Decision ids use the ``pol-<16 hex>`` shape from ``gateway/app/policy/decisions.py``.
The first failing rule wins. Approval is a flag on an allow, not a seventh deny.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from slack_hub.db import TERMINAL_STATES
from slack_hub.ids import new_decision_id
from slack_hub.settings import HubSettings

Action = Literal["create", "dispatch", "approve", "worker_turn", "fallback_deliver"]
ActorType = Literal["slack_user", "bot", "worker", "coordinator", "partner_gateway", "system"]
CheckName = Literal["org", "channel", "requester", "bot", "task", "budget"]

_CHECKS: tuple[CheckName, ...] = ("org", "channel", "requester", "bot", "task", "budget")

_DISPATCHABLE: dict[str, frozenset[str]] = {
    "create": frozenset({"", "received"}),
    "dispatch": frozenset({"queued"}),
    "approve": frozenset({"pending_approval"}),
    "worker_turn": frozenset({"awaiting_worker", "dispatched"}),
    "fallback_deliver": frozenset({"awaiting_worker", "dispatched"}),
}


@dataclass(frozen=True)
class PolicyInput:
    org_id: str
    channel_id: str
    requester_user_id: str
    bot_id: str
    task_id: str
    task_state: str
    action: Action
    actor_type: ActorType
    actor_id: str
    estimated_credits: Decimal
    spent_credits: Decimal
    budget_credits: Decimal
    is_slack_connect_channel: bool


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    reason_code: str
    requires_approval: bool
    checks: dict[str, str]
    decision_id: str = field(default_factory=new_decision_id)


def _decision(
    allowed: bool,
    reason: str,
    requires_approval: bool,
    checks: dict[str, str],
    decision_id: str,
) -> PolicyDecision:
    return PolicyDecision(
        allowed=allowed,
        reason_code=reason,
        requires_approval=requires_approval,
        checks=checks,
        decision_id=decision_id,
    )


def check(inp: PolicyInput, settings: HubSettings) -> PolicyDecision:
    """Evaluate org, channel, requester, bot, task, worker actor, then budget."""
    decision_id = new_decision_id()
    checks: dict[str, str] = {name: "pass" for name in _CHECKS}

    def deny(check_name: CheckName, reason: str) -> PolicyDecision:
        checks[check_name] = "fail"
        return _decision(False, reason, False, dict(checks), decision_id)

    if inp.org_id not in set(settings.hub_allowed_teams):
        return deny("org", "org_not_allowed")

    channel = settings.hub_allowed_channels.get(inp.channel_id)
    if (
        channel is None
        or not channel.slack_connect
        or not inp.is_slack_connect_channel
        or channel.org_id != inp.org_id
    ):
        return deny("channel", "channel_not_allowed")

    requesters = settings.hub_allowed_requesters.get(inp.org_id, [])
    if "*" not in requesters and inp.requester_user_id not in requesters:
        return deny("requester", "requester_not_allowed")

    bot = settings.hub_worker_bots.get(inp.bot_id)
    if bot is None or inp.bot_id not in channel.bots:
        return deny("bot", "bot_not_allowed")

    if inp.task_state in TERMINAL_STATES or inp.task_state not in _DISPATCHABLE[inp.action]:
        return deny("task", "task_not_dispatchable")

    if inp.action in {"create", "dispatch"} and inp.actor_type in {"worker", "bot"}:
        return _decision(False, "worker_dispatch_forbidden", False, dict(checks), decision_id)

    estimated = Decimal(inp.estimated_credits)
    spent = Decimal(inp.spent_credits)
    budget = Decimal(inp.budget_credits)
    if spent + estimated > budget:
        return deny("budget", "budget_exceeded")

    requires = bool(bot.requires_approval) or estimated > settings.auto_approve_max(inp.org_id)
    return _decision(True, "allowed", requires, dict(checks), decision_id)
