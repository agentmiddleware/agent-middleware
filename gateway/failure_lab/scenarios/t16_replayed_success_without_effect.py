"""Test 16: a replayed success whose original never landed."""

from __future__ import annotations

from typing import Any

from failure_lab.configurations import (
    ALL_CONFIGURATIONS,
    AttemptOutcome,
    Configuration,
    Target,
)
from failure_lab.faults import FaultMode
from failure_lab.identity import OperationIdentity
from failure_lab.scenarios.base import Verdict
from failure_lab.scenarios.t15_success_without_effect import SuccessWithoutEffect


class ReplayedSuccessWithoutEffect(SuccessWithoutEffect):
    """A same key retry replays a stored success that never had an effect.

    The ``STORED_SUCCESS_WITHOUT_EFFECT`` fault lets the tool store its real
    success result as its idempotency answer but never write the effect row.
    The agent then retries under the same key, as a careful client does.

    Where a store answers the retry (the native downstream, or the gateway's
    own idempotency record) the replay repeats a success that was never true,
    and repeating it adds no evidence. Where nothing stores the answer (the
    naive direct call) the retry executes for real. Every configuration is
    ``OBSERVED``, as in T15.
    """

    test_id = "T16"
    tier = "fast"
    title = "Replayed success without an effect"
    claim = (
        "Replaying a stored success does not establish that the original "
        "downstream effect exists; a replay repeats the first answer."
    )
    expected = {
        Configuration.DIRECT_NAIVE.value: Verdict.OBSERVED.value,
        Configuration.DIRECT_NATIVE.value: Verdict.OBSERVED.value,
        Configuration.GATEWAY_NATIVE.value: Verdict.OBSERVED.value,
        Configuration.GATEWAY_NAIVE.value: Verdict.OBSERVED.value,
    }
    configurations = ALL_CONFIGURATIONS
    limitations = (
        "The stored answer without an effect is injected inside the simulated "
        "tool's own idempotency store. It models a store and a system of record "
        "that disagree, not each way that can happen.",
        "OBSERVED records a measurement. No layer enabled in the lab "
        "configurations is documented to check a replayed answer against the "
        "system of record.",
    )

    fault_mode = FaultMode.STORED_SUCCESS_WITHOUT_EFFECT
    payment_id = "pay_t16"

    async def drive(
        self, target: Target, identity: OperationIdentity, refund: Any
    ) -> list[AttemptOutcome]:
        first = await target.agent.submit(identity, refund)
        retry = await target.agent.submit(identity.retry(), refund)
        return [first, retry]
