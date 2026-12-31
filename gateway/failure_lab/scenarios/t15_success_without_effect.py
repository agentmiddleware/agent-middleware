"""Test 15: a clean success with no effect behind it."""

from __future__ import annotations

from typing import Any

from failure_lab.configurations import (
    ALL_CONFIGURATIONS,
    AttemptOutcome,
    Configuration,
    Target,
)
from failure_lab.faults import FaultMode, FaultPlan
from failure_lab.identity import OperationIdentity
from failure_lab.scenarios.base import (
    ConfigurationResult,
    EventLog,
    Scenario,
    Verdict,
)


def fault_applied(target: Target, operation_id: str, mode: FaultMode) -> bool:
    """True when the armed fault really crossed the tool for this operation."""
    return any(
        crossing.fault == mode.value
        for crossing in target.injector.crossings(operation_id=operation_id)
    )


def attempt_summary(attempt: AttemptOutcome) -> dict[str, Any]:
    return {
        "status": attempt.status,
        "client_visible_state": attempt.client_visible_state,
        "receipt_id": attempt.receipt_id,
        "receipt_outcome": (attempt.receipt or {}).get("outcome"),
        "replayed": bool((attempt.refund or {}).get("replayed")),
    }


class SuccessWithoutEffect(Scenario):
    """The tool answers a normal success, but its write never becomes durable.

    One refund, one call. The ``SUCCESS_WITHOUT_EFFECT`` fault lets the real
    tool body build its real success result and then rolls the write back,
    so the caller is told the refund succeeded and the effect ledger holds no
    row for it.

    Nothing enabled in the lab configurations is documented to catch this.
    A gateway ``success`` receipt says a valid response reached the gateway;
    it does not claim the effect is proven (``docs/failure-semantics.md``).
    The outcome pilot (``docs/outcome-pilot.md``) polls successful dispatches
    against a provider, but it is not enabled here. So every configuration
    is ``OBSERVED``: the run measures what each layer reports against what
    the ledger holds, and records it. The independent read back
    (``--readback``) is what can tell the difference.
    """

    test_id = "T15"
    title = "Success without an effect"
    claim = (
        "A success answer from the tool is not evidence that the downstream "
        "effect exists; only a read of the system of record can show it."
    )
    tier = "fast"
    configurations = ALL_CONFIGURATIONS
    expected = {
        Configuration.DIRECT_NAIVE.value: Verdict.OBSERVED.value,
        Configuration.DIRECT_NATIVE.value: Verdict.OBSERVED.value,
        Configuration.GATEWAY_NATIVE.value: Verdict.OBSERVED.value,
        Configuration.GATEWAY_NAIVE.value: Verdict.OBSERVED.value,
    }
    limitations = (
        "The lost write is injected inside the simulated tool. A real tool can "
        "lose a write in more ways (a failed queue, a rolled back database "
        "transaction after the response); this models the outcome, not each "
        "cause.",
        "OBSERVED records a measurement. No layer enabled in the lab "
        "configurations is documented to detect a success without an effect, "
        "so there is nothing to pass or fail.",
    )

    fault_mode = FaultMode.SUCCESS_WITHOUT_EFFECT
    payment_id = "pay_t15"

    async def run_configuration(
        self, target: Target, log: EventLog
    ) -> ConfigurationResult:
        operation_id, refund = self.refund(self.payment_id)
        target.injector.arm(
            FaultPlan(
                mode=self.fault_mode,
                operation_id=operation_id,
                remaining=1,
                label=f"{self.test_id} {self.fault_mode.value}",
            )
        )
        identity = OperationIdentity.first_attempt(operation_id)
        attempts = await self.drive(target, identity, refund)
        applied = fault_applied(target, operation_id, self.fault_mode)
        if not applied:
            raise RuntimeError(
                f"{self.test_id} premise broken: the {self.fault_mode.value} "
                "fault did not cross the tool, so nothing here was measured"
            )
        executions = target.ledger.execution_count(operation_id)
        measurements = await self.measure(
            target, attempts, operation_ids=[operation_id]
        )
        summaries = [attempt_summary(a) for a in attempts]
        log.emit(
            "attempts.finished",
            f"{len(attempts)} attempt(s), {executions} effect row(s)",
            scenario=self.test_id,
            configuration=target.configuration.value,
            attempts=summaries,
            downstream_executions=executions,
        )
        told = ", ".join(
            f"{s['status']}"
            + (f" (receipt {s['receipt_outcome']})" if s["receipt_outcome"] else "")
            + (" (replayed)" if s["replayed"] and s["status"] != "replayed" else "")
            for s in summaries
        )
        return self.result(
            target,
            verdict=Verdict.OBSERVED,
            observation=(
                f"the caller was told: {told}; the effect ledger holds "
                f"{executions} row(s) for the operation"
            ),
            measurements=measurements,
            attempts=attempts,
            remaining_risks=[
                "a caller that trusts the success answer believes a refund "
                "happened that the system of record does not hold",
            ],
            extra={
                "operation_id": operation_id,
                "idempotency_key": identity.idempotency_key,
                "fault_mode": self.fault_mode.value,
                "fault_applied": applied,
                "attempts": summaries,
                "downstream_executions": executions,
            },
        )

    async def drive(
        self, target: Target, identity: OperationIdentity, refund: Any
    ) -> list[AttemptOutcome]:
        return [await target.agent.submit(identity, refund)]
