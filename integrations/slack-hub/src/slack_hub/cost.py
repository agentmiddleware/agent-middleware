"""Per-dispatch credit cost estimation for Slack hub turns."""

from __future__ import annotations

from decimal import Decimal

# Dispatch kinds that the coordinator may invoke. Keep in sync with
# SlackHubCoordinator dispatch entry points.
DISPATCH_MENTION = "mention"
DISPATCH_THREAD_REPLY = "thread_reply"
DISPATCH_SLASH_COMMAND = "slash_command"
DISPATCH_REACTION = "reaction"
DISPATCH_APP_HOME = "app_home"

# Flat floors per kind. Override via estimate_dispatch_cost when token usage
# is known. These are not synthetic billing claims; they are local limiter
# units consumed before a turn runs.
_KIND_FLOOR: dict[str, Decimal] = {
    DISPATCH_MENTION: Decimal(1),
    DISPATCH_THREAD_REPLY: Decimal(1),
    DISPATCH_SLASH_COMMAND: Decimal(1),
    DISPATCH_REACTION: Decimal("0.25"),
    DISPATCH_APP_HOME: Decimal("0.5"),
}


def estimate_dispatch_cost(kind: str, *, token_estimate: int | None = None) -> Decimal:
    """Return the credit cost to reserve for one dispatch of ``kind``.

    Policy knobs worth tuning with product input:
      - flat floors per kind (reactions cheaper than mentions)
      - optional scaling by ``token_estimate`` when the model path is known
      - a non-zero floor so empty turns still consume budget

    The limiter rejects negative costs. Unknown kinds use a floor of 1.
    """
    floor = _KIND_FLOOR.get(kind, Decimal(1))
    if token_estimate is None:
        return floor
    if token_estimate < 0:
        raise ValueError("token_estimate must be >= 0")
    # One credit per 1k tokens on top of the kind floor.
    return floor + (Decimal(token_estimate) / Decimal(1000))
