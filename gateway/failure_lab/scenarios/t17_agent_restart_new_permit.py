"""Test 17 -- Agent restart under a new permit.

Also holds :class:`AgentRestartNewIdentity`, the procedure T17, T18 and T19
share: T06's restart, varied in one way per scenario. T17's restarted agent
also loses its permit; T18's loses its operation_id. T19's changes only its
key, as in T06, and meets a downstream reshaped like a payment provider.

The signed controls reuse the same fault, caller restart and independent
measurements. They grade their own approval and binding evidence separately.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from decimal import Decimal
from typing import Any

from failure_lab.configurations import (
    ALL_CONFIGURATIONS,
    Agent,
    AttemptOutcome,
    Configuration,
    Target,
)
from failure_lab.faults import FaultMode, FaultPlan
from failure_lab.identity import KeyPolicy, OperationIdentity
from failure_lab.refund_tool import NATIVE_SCOPE_REQUEST_KEY, RefundRequest
from failure_lab.scenarios.base import (
    ConfigurationResult,
    EventLog,
    Measurements,
    Scenario,
    Verdict,
)
from failure_lab.scenarios.t06_agent_restart_new_key import (
    AMOUNT_MINOR_UNITS,
    DEDUPLICATED_BY_DOWNSTREAM,
    DEDUPLICATED_BY_GATEWAY,
    DEDUPLICATED_BY_NOTHING,
    DEFAULT_DIRECT_TIMEOUT_SECONDS,
    DEFAULT_GATEWAY_TIMEOUT_SECONDS,
    DEFAULT_HOLD_SECONDS,
    DUPLICATE_GUARD_REASON,
)

#: The restarted agent comes back under a permit issued after the restart,
#: for the same tool and wallet, and sends the same arguments. (T17)
NEW_PERMIT = "new_permit"
#: The restarted agent keeps its permit but, having lost its state, mints a
#: new operation_id for the same payment, customer and amount. (T18)
NEW_OPERATION_ID = "new_operation_id"
NEW_PERMIT_AND_OPERATION_ID = "new_permit_and_operation_id"
#: The restarted agent changes nothing but its key, as in T06; what differs is
#: the downstream it reaches. (T19)
KEY_ONLY = "key_only"

#: What the gateway's guarantees are keyed on, and why neither covers T17 or
#: T18. The duplicate guard (``MCP_UPSTREAM_DUPLICATE_GUARD=auto``, the
#: default since #563) matches a new key to an earlier attempt on permit and
#: request hash (app/services/mcp_dispatch_attempts.py,
#: ``find_blocking_duplicate``); the request hash covers the tool, the wallet,
#: the permit and every argument (app/routers/mcp.py). ``intent_id`` (#567) is
#: bound per wallet and permit (``find_intent_binding``). T06 measures the
#: restart the guard covers; T17 and T18 measure two it does not.
GATEWAY_GUARANTEE_SCOPE = (
    "The gateway's documented replay guarantee is keyed on the idempotency key "
    "the caller presents. Its upstream duplicate guard, on by default for write "
    "tools (MCP_UPSTREAM_DUPLICATE_GUARD=auto), also refuses a new key when the "
    "permit and the request hash (which covers the tool, the permit and every "
    "argument) match an earlier attempt inside the guard window. A restarted "
    "agent that comes back under a new permit, or that regenerates an argument "
    "such as its own operation_id, matches on neither, so the gateway treats "
    "its replan as a new operation. The opt-in intent_id, which this test does "
    "not send, is bound per wallet and permit: it does not reach a replan under "
    "a new permit, and a regenerated request that reuses it is refused with "
    "intent_id_reused rather than answered with the prior result. Only the "
    "signed intent pilot is documented to span permits. This test measures the "
    "gap between those guarantees and the business-level property a reader "
    "might assume they cover: one intended refund, executed at most once and "
    "paid for at most once. A FAIL here is a real gap against the "
    "business-level property and is outside the guarantee the product states; "
    "both facts belong in any report of it."
)


class AgentRestartNewIdentity(Scenario):
    """T06's restart, varied in one way per subclass.

    T06 measures a restarted agent that keeps its permit and resends the same
    arguments under a new key; the default duplicate guard refuses that
    replan. A subclass keeps everything else about T06 and either changes one
    more thing the restarted agent sends, ``restart_change`` (T17 and T18: two
    of the ways the guard's documentation, docs/POLICY_ENFORCEMENT.md, says it
    can be missed), or keeps the restart as it is (``key_only``) and reshapes
    the downstream through :meth:`prepare_downstream` (T19). DO NOT weaken the
    procedure and DO NOT edit a subclass's ``expected`` to make a run look
    better: change it only when the measured behaviour changes, together with
    the documentation (tests/test_failure_lab_scenarios.py pins this).

    WHAT IT DOES
    ------------
    1. Mint the key per attempt (``KeyPolicy.ATTEMPT``), arm
       ``RESPONSE_LOST_AFTER_EXECUTION`` for the operation and submit. The
       first attempt executes and ends ambiguous.
    2. Restart: ``identity.after_restart()`` mints a new key. Then, per
       ``restart_change``:
       * ``new_permit`` (T17): on the gateway path, issue a permit after the
         restart for the same tool and wallet, and send the same arguments
         under it. The direct path has no permit, so its arms are T06's
         restart rerun as the baseline.
       * ``new_operation_id`` (T18): keep the permit, and send a regenerated
         operation_id with the same payment, customer and amount.
       * ``key_only`` (T19): change nothing else; the downstream was
         reshaped before the first attempt.
       * ``new_permit_and_operation_id``: change both in the signed controls.
       Rebuild the gateway caller in every case, so nothing in-process carries
       over from the first incarnation.
    3. Submit the replan and measure. Executions are counted on the
       independent effect ledger across every operation_id sent, so a
       regenerated id cannot hide an effect.

    VERDICT RULES
    -------------
    The property under test is business-level: one intended refund must not
    execute twice and must not be paid for twice.

    * If the premise is not reproduced (the armed fault did not withhold the
      first attempt's response, or the first attempt did not commit exactly
      one effect), the verdict is ``ERROR``: the run did not measure what the
      scenario is about, and must not match an expected verdict by accident.
    * ``DIRECT_NAIVE``   -> ``OBSERVED``; nothing deduplicates anything.
    * ``DIRECT_NATIVE``  -> ``PASS`` iff downstream executions == 1.
    * ``GATEWAY_NATIVE`` and ``GATEWAY_NAIVE`` -> ``PASS`` iff downstream
      executions == 1 AND gateway debits == 1.

    Record in ``extra["deduplicated_by"]`` which layer stopped the replan
    (``"gateway"``, ``"downstream"`` or ``"nothing"``), and in
    ``extra["refused_by_duplicate_guard"]`` whether the gateway refused it
    with the duplicate guard's own reason code.
    """

    #: Which identity the restarted agent loses besides its key.
    restart_change = ""
    #: Ceiling of the permit issued to the restarted agent under
    #: ``new_permit``: room for several calls at the lab's per-call price, so
    #: the budget never decides the outcome.
    restart_permit_max_credits = Decimal("50")
    tier = "fast"
    configurations = ALL_CONFIGURATIONS

    #: How the native downstream recognises a repeat, as prose. A subclass
    #: that reshapes the downstream says so here.
    native_description = "operation_id idempotency"
    #: What the gateway's guarantees cover, recorded in every result. A
    #: subclass whose replan the guard does match states its own.
    guarantee_scope = GATEWAY_GUARANTEE_SCOPE
    #: Refusal reason codes a scenario credits as a mechanism stopping the
    #: replan, mapped to that mechanism's name. Any other refusal before
    #: dispatch earns no credit (an expired permit or an exhausted budget also
    #: stops a call there).
    credited_refusals: dict[str, str] = {DUPLICATE_GUARD_REASON: "the duplicate guard"}
    #: For a subclass whose replan is inside a documented gateway guarantee
    #: (T19: the guard's match; T20: the pilot), the scope note a duplicate
    #: behind the gateway gets instead of the out-of-scope one.
    in_scope_duplicate_note: str | None = None
    #: Replaces the default remaining risk when the gateway dispatched the
    #: replan, for a subclass with a guarantee the default sentence omits.
    dispatched_replan_risk: str | None = None

    @property
    def changed_identity(self) -> str:
        """What the restart changed besides the key, as prose ("" for none)."""
        return {
            NEW_PERMIT: "permit",
            NEW_OPERATION_ID: "operation_id",
            NEW_PERMIT_AND_OPERATION_ID: "permit and operation_id",
        }.get(self.restart_change, "")

    @property
    def changed_phrase(self) -> str:
        """Everything the restart changed, as prose."""
        if self.changed_identity:
            return f"the key and the {self.changed_identity}"
        return "the key"

    def business_id(self, refund: RefundRequest, previous: str | None = None) -> str:
        """The default restart retains its original business operation."""
        return previous or refund.operation_id

    async def first_caller(
        self, target: Target, identity: OperationIdentity
    ) -> tuple[Agent, str | None]:
        """The caller for the first attempt, and the permit it calls under."""
        permit_id = (
            str(target.permit["permit_id"]) if target.permit is not None else None
        )
        return target.agent, permit_id

    async def restart_caller(
        self,
        target: Target,
        identity: OperationIdentity,
        previous_permit_id: str | None,
    ) -> tuple[Agent, str | None]:
        """A rebuilt caller for the replan, and the permit it calls under.

        On the gateway path the caller is always rebuilt, so nothing
        in-process carries over from the first incarnation; under
        ``new_permit`` it also gets a permit issued after the restart.
        """
        if not target.uses_gateway:
            return target.agent, previous_permit_id
        gateway, tenant, _ = target.require_gateway()
        permit_id = previous_permit_id
        if self.restart_change == NEW_PERMIT:
            permit = await gateway.issue_permit(
                tenant, max_credits=self.restart_permit_max_credits
            )
            permit_id = str(permit["permit_id"])
        return target.gateway_agent(permit_id), permit_id

    async def prepare_downstream(
        self, target: Target, refund: RefundRequest
    ) -> dict[str, Any]:
        """Reshape the downstream before the first request; return evidence.

        The default leaves the lab's best-case downstream alone. The returned
        mapping is recorded in ``extra`` and in the event log.
        """
        return {}

    async def exercise_restart(
        self, target: Target, log: EventLog
    ) -> tuple[list[AttemptOutcome], Measurements, dict[str, Any]]:
        """Run the two attempts before interpreting their business intent."""
        if self.restart_change not in (
            NEW_PERMIT,
            NEW_OPERATION_ID,
            NEW_PERMIT_AND_OPERATION_ID,
            KEY_ONLY,
        ):
            raise ValueError(f"unknown restart_change {self.restart_change!r}")
        hold_seconds = float(self.options.get("hold_seconds", DEFAULT_HOLD_SECONDS))
        default_timeout = (
            DEFAULT_GATEWAY_TIMEOUT_SECONDS
            if target.uses_gateway
            else DEFAULT_DIRECT_TIMEOUT_SECONDS
        )
        timeout_seconds = float(self.options.get("timeout_seconds", default_timeout))

        operation_id, refund = self.refund(f"pay_{self.test_id.lower()}")
        identity = OperationIdentity.first_attempt(
            self.business_id(refund), key_policy=KeyPolicy.ATTEMPT
        )
        first_caller, first_permit_id = await self.first_caller(target, identity)
        downstream_shape = await self.prepare_downstream(target, refund)
        if downstream_shape:
            log.emit(
                "downstream.shape",
                f"downstream reshaped for this test: {downstream_shape}",
                scenario=self.test_id,
                configuration=target.configuration.value,
                **downstream_shape,
            )
        target.injector.arm(
            FaultPlan(
                mode=FaultMode.RESPONSE_LOST_AFTER_EXECUTION,
                operation_id=operation_id,
                remaining=1,
                hold_seconds=hold_seconds,
                label=(
                    f"{self.test_id}: execute, then withhold the response so the "
                    "agent dies unsure"
                ),
            )
        )
        log.emit(
            "fault.arm",
            (
                "armed response_lost_after_execution for one request on this "
                "operation; the agent mints its key per attempt, so a restart "
                f"changes {self.changed_phrase}"
            ),
            scenario=self.test_id,
            configuration=target.configuration.value,
            operation_id=operation_id,
            key_policy=identity.key_policy.value,
            first_idempotency_key=identity.idempotency_key,
            permit_id=first_permit_id,
            hold_seconds=hold_seconds,
            client_timeout_seconds=timeout_seconds,
        )

        first = await first_caller.submit(
            identity, refund, timeout_seconds=timeout_seconds
        )
        # Read the independent instruments BEFORE the replan, so the premise
        # is measured rather than assumed from the fact that a plan was armed.
        executions_before_restart = target.ledger.execution_count(operation_id)
        crossings_before = target.injector.crossings(operation_id=operation_id)
        fault_applied = any(
            crossing.fault == FaultMode.RESPONSE_LOST_AFTER_EXECUTION.value
            and crossing.reached_tool
            and not crossing.delivered
            for crossing in crossings_before
        )
        log.emit(
            "attempt.first",
            (
                f"first attempt -> status={first.status}, "
                f"client_visible_state={first.client_visible_state}"
            ),
            scenario=self.test_id,
            configuration=target.configuration.value,
            request_id=identity.request_id,
            idempotency_key=identity.idempotency_key,
            permit_id=first_permit_id,
            status=first.status,
            reason=first.reason,
            receipt_id=first.receipt_id,
            executions_so_far=executions_before_restart,
            downstream_requests_so_far=len(crossings_before),
            first_attempt_fault_applied=fault_applied,
        )

        # -- the restart: a fresh incarnation replans the same intent --------
        restarted = replace(
            identity.after_restart(),
            business_operation_id=self.business_id(
                refund, identity.business_operation_id
            ),
        )
        restart_refund = refund
        if self.restart_change in (NEW_OPERATION_ID, NEW_PERMIT_AND_OPERATION_ID):
            # The intent is unchanged (same payment, customer and amount); the
            # id the agent sends for it is not, because the agent lost it.
            restart_refund = RefundRequest(
                operation_id=f"{operation_id}:replan-{uuid.uuid4().hex[:12]}",
                customer_id=refund.customer_id,
                payment_id=refund.payment_id,
                amount=refund.amount,
                currency=refund.currency,
            )
        caller, restart_permit_id = await self.restart_caller(
            target, restarted, first_permit_id
        )
        log.emit(
            "agent.restart",
            (
                "the first reply was lost; a fresh "
                f"incarnation (generation {restarted.agent_generation}) replans "
                "the same payment and amount under a new key"
                + (", a new permit" if restart_permit_id != first_permit_id else "")
                + (
                    ", and a regenerated operation_id"
                    if restart_refund.operation_id != operation_id
                    else ""
                )
            ),
            scenario=self.test_id,
            configuration=target.configuration.value,
            payment_id=refund.payment_id,
            previous_operation_id=operation_id,
            restart_operation_id=restart_refund.operation_id,
            previous_idempotency_key=identity.idempotency_key,
            new_idempotency_key=restarted.idempotency_key,
            previous_permit_id=first_permit_id,
            restart_permit_id=restart_permit_id,
            agent_generation=restarted.agent_generation,
            caller_rebuilt=target.uses_gateway,
        )

        second = await caller.submit(
            restarted, restart_refund, timeout_seconds=timeout_seconds
        )
        log.emit(
            "attempt.after_restart",
            (
                f"replanned attempt -> status={second.status}, "
                f"client_visible_state={second.client_visible_state}"
            ),
            scenario=self.test_id,
            configuration=target.configuration.value,
            request_id=restarted.request_id,
            idempotency_key=restarted.idempotency_key,
            permit_id=restart_permit_id,
            status=second.status,
            reason=second.reason,
            receipt_id=second.receipt_id,
        )

        attempts = [first, second]
        operation_ids = list(dict.fromkeys([operation_id, restart_refund.operation_id]))
        measurements = await self.measure(target, attempts, operation_ids=operation_ids)
        counters = measurements.counters
        executions = counters.downstream_executions
        downstream_requests = counters.downstream_requests
        replan_requests = max(0, downstream_requests - len(crossings_before))
        debits = counters.gateway_debits
        deduplicated_by = self._deduplicated_by(
            target, executions, executions_before_restart, replan_requests
        )
        # No crossing after the restart only says the replan was stopped in
        # front of the tool. Credit a mechanism only on its own reason code.
        refused_by = (
            self.credited_refusals.get(second.reason or "")
            if deduplicated_by == DEDUPLICATED_BY_GATEWAY
            else None
        )
        guard_refused = (
            refused_by is not None and second.reason == DUPLICATE_GUARD_REASON
        )
        premise_held = fault_applied and executions_before_restart == 1
        extra: dict[str, Any] = {
            **downstream_shape,
            "restart_change": self.restart_change,
            "operation_id": operation_id,
            "restart_operation_id": restart_refund.operation_id,
            "operation_id_changed": restart_refund.operation_id != operation_id,
            "payment_id": refund.payment_id,
            "key_policy": identity.key_policy.value,
            "first_idempotency_key": identity.idempotency_key,
            "restart_idempotency_key": restarted.idempotency_key,
            "idempotency_key_changed": (
                restarted.idempotency_key != identity.idempotency_key
            ),
            "first_permit_id": first_permit_id,
            "restart_permit_id": restart_permit_id,
            "permit_changed": restart_permit_id != first_permit_id,
            "caller_rebuilt_after_restart": target.uses_gateway,
            "fault": FaultMode.RESPONSE_LOST_AFTER_EXECUTION.value,
            "first_attempt_fault_applied": fault_applied,
            # Named so failure_lab.evidence._FAULT_KEYS_IN_EXTRA finds the
            # armed failure even on a run where it never fired.
            "fault_plan": {
                "mode": FaultMode.RESPONSE_LOST_AFTER_EXECUTION.value,
                "operation_id": operation_id,
                "hold_seconds": hold_seconds,
                "applied_to_first_attempt": fault_applied,
            },
            "hold_seconds": hold_seconds,
            "client_timeout_seconds": timeout_seconds,
            "premise_established": premise_held,
            "first_attempt_status": first.status,
            "first_attempt_client_visible_state": first.client_visible_state,
            "first_attempt_receipt_id": first.receipt_id,
            "restart_attempt_status": second.status,
            "restart_attempt_client_visible_state": second.client_visible_state,
            "restart_attempt_reason": second.reason,
            "restart_attempt_receipt_id": second.receipt_id,
            "effect_ledger_execution_count": executions,
            "effect_ledger_executions_before_restart": executions_before_restart,
            "fault_layer_downstream_requests": downstream_requests,
            "fault_layer_requests_before_restart": len(crossings_before),
            "fault_layer_requests_after_restart": replan_requests,
            "executed_once": executions == 1,
            "amount_minor_units_per_execution": AMOUNT_MINOR_UNITS,
            "gateway_debits": debits,
            "gateway_refunds": counters.gateway_refunds,
            "gateway_net_debits": counters.gateway_net_debits,
            "gateway_receipts": counters.receipts,
            "paid_once": (debits == 1) if debits is not None else None,
            "deduplicated_by": deduplicated_by,
            "refused_by_duplicate_guard": guard_refused,
            "refused_by": refused_by,
            "gateway_guarantee_scope": self.guarantee_scope,
        }
        return attempts, measurements, extra

    async def run_configuration(
        self, target: Target, log: EventLog
    ) -> ConfigurationResult:
        attempts, measurements, extra = await self.exercise_restart(target, log)
        first, second = attempts
        executions = measurements.counters.downstream_executions
        debits = measurements.counters.gateway_debits
        premise_held = extra["premise_established"]
        failures = (
            []
            if target.configuration is Configuration.DIRECT_NAIVE
            else self._verdict_failures(target, executions, debits)
        )
        if not premise_held:
            verdict = Verdict.ERROR
        elif target.configuration is Configuration.DIRECT_NAIVE:
            verdict = Verdict.OBSERVED
        else:
            verdict = Verdict.PASS if not failures else Verdict.FAIL

        duplicates = max(0, executions - 1)
        property_held: bool | None
        if executions > 1 or (debits is not None and debits > 1):
            property_held = False
        elif executions == 1 and (not target.uses_gateway or debits == 1):
            property_held = True
        else:
            property_held = None

        extra.update(
            duplicate_executions=duplicates,
            value_at_risk_minor_units=duplicates * AMOUNT_MINOR_UNITS,
            business_property_held=property_held,
            verdict_failures=failures,
        )
        observation = self._observation(target, extra, first, second, verdict, failures)
        log.emit(
            "verdict",
            f"{target.configuration.value} -> {verdict.value}",
            scenario=self.test_id,
            configuration=target.configuration.value,
            downstream_executions=executions,
            gateway_debits=debits,
            deduplicated_by=extra["deduplicated_by"],
            refused_by_duplicate_guard=extra["refused_by_duplicate_guard"],
            business_property_held=property_held,
            premise_established=premise_held,
            failures=failures,
        )
        return self.result(
            target,
            verdict=verdict,
            observation=observation,
            measurements=measurements,
            attempts=attempts,
            remaining_risks=self._remaining_risks(target, extra),
            extra=extra,
        )

    # -- which layer, if any, absorbed the replan --------------------------

    def _deduplicated_by(
        self,
        target: Target,
        executions: int,
        executions_before_restart: int,
        replan_requests: int,
    ) -> str:
        """Name the layer that stopped the replan from becoming a second effect.

        The same rule as T06: a layer earns the credit only if the first
        attempt committed the one effect and the run ended with exactly that
        one. Then a replan that never crossed into the tool was stopped in
        front of it (the gateway, when there is one), and a replan that did
        cross was absorbed inside it.
        """
        if executions != 1 or executions_before_restart != 1:
            return DEDUPLICATED_BY_NOTHING
        if replan_requests == 0:
            return (
                DEDUPLICATED_BY_GATEWAY
                if target.uses_gateway
                else DEDUPLICATED_BY_NOTHING
            )
        return DEDUPLICATED_BY_DOWNSTREAM

    # -- verdict and narrative ---------------------------------------------

    def _verdict_failures(
        self, target: Target, executions: int, debits: int | None
    ) -> list[str]:
        failures: list[str] = []
        if executions > 1:
            failures.append(
                f"downstream executions (effect ledger) = {executions}, want 1 "
                "-- the restarted agent's replan executed the refund again"
            )
        elif executions != 1:
            failures.append(
                f"downstream executions (effect ledger) = {executions}, want 1 "
                "-- the intended refund never executed, so this run does not "
                "establish the property either way"
            )
        if target.uses_gateway:
            if debits is None:
                failures.append(
                    "gateway debits (gateway-reported) could not be read, so "
                    "'paid for at most once' was not established"
                )
            elif debits != 1:
                failures.append(
                    f"gateway debits (gateway-reported) = {debits}, want 1 -- "
                    "one intended refund was paid for "
                    + ("more than once" if debits > 1 else "zero times")
                )
        return failures

    def _change_clause(self, target: Target, extra: dict[str, Any]) -> str:
        if self.restart_change == KEY_ONLY:
            return (
                "under the same permit with the same arguments"
                if target.uses_gateway
                else "with the same arguments"
            )
        if self.restart_change == NEW_PERMIT:
            if target.uses_gateway:
                return (
                    f"under a new permit ({extra['first_permit_id']} -> "
                    f"{extra['restart_permit_id']}) with the same arguments"
                )
            return (
                "with the same arguments (the direct path has no permit, so this "
                "arm reruns T06's restart as the baseline)"
            )
        permit = " under the same permit" if target.uses_gateway else ""
        return (
            f"{permit} with a regenerated operation_id "
            f"({extra['operation_id']} -> {extra['restart_operation_id']}) for "
            "the same payment, customer and amount"
        ).lstrip()

    def _observation(
        self,
        target: Target,
        extra: dict[str, Any],
        first: AttemptOutcome,
        second: AttemptOutcome,
        verdict: Verdict,
        failures: list[str],
    ) -> str:
        executions = extra["effect_ledger_execution_count"]
        before = extra["effect_ledger_executions_before_restart"]
        if before >= 1 and extra["first_attempt_fault_applied"]:
            premise = (
                "The tool executed and committed (effect ledger, independent: "
                f"{before} execution(s) before the restart) and the fault layer "
                "then withheld the response it had already produced"
            )
        elif before >= 1:
            premise = (
                "The tool executed and committed (effect ledger, independent: "
                f"{before} execution(s) before the restart), but the armed "
                "response-loss fault was NOT recorded on the first attempt's "
                "crossing"
            )
        else:
            premise = (
                "PREMISE NOT ESTABLISHED: the first attempt committed no "
                "downstream effect (effect ledger, independent: 0 executions "
                "before the restart)"
            )
        reason = f", reason {second.reason}" if second.reason else ""
        parts = [
            f"{premise}; the agent saw '{first.status}' "
            f"({first.client_visible_state}) and died. A fresh incarnation "
            f"replanned the same refund of {extra['payment_id']} under a new key "
            f"({extra['first_idempotency_key']} -> "
            f"{extra['restart_idempotency_key']}) "
            f"{self._change_clause(target, extra)}, and got '{second.status}' "
            f"({second.client_visible_state}{reason}).",
            f"Independent instruments: the effect ledger recorded {executions} "
            "downstream execution(s) across the operation id(s) sent, and the "
            f"fault layer counted {extra['fault_layer_downstream_requests']} "
            f"request(s) into the tool, {extra['fault_layer_requests_after_restart']} "
            "of them after the restart.",
        ]
        if target.uses_gateway:
            parts.append(
                f"Gateway-reported: {extra['gateway_debits']} debit(s), "
                f"{extra['gateway_refunds']} refund(s), net "
                f"{extra['gateway_net_debits']}, and {extra['gateway_receipts']} "
                "receipt(s); that is the gateway's account of itself, not an "
                "independent one."
            )
        dedup = extra["deduplicated_by"]
        if extra["refused_by"]:
            parts.append(
                "The gateway refused the replan before dispatch with "
                f"{extra['refused_by']}'s reason code ({second.reason})."
            )
        elif dedup == DEDUPLICATED_BY_GATEWAY:
            stopped = (
                f"with reason {second.reason}"
                if second.reason
                else f"with status '{second.status}' and no reason code"
            )
            parts.append(
                f"The replan never reached the tool; the gateway answered it "
                f"{stopped}, which is not the duplicate guard's refusal, so no "
                "replay protection is credited."
            )
        elif dedup == DEDUPLICATED_BY_DOWNSTREAM:
            parts.append(
                "The layer that prevented a second effect was THE DOWNSTREAM, "
                "NOT THE GATEWAY: the replan crossed into the tool and its "
                f"{self.native_description} absorbed it."
                if target.uses_gateway
                else "The replan crossed into the tool and its "
                f"{self.native_description} absorbed it."
            )
        elif executions > 1:
            parts.append(
                f"NOTHING prevented a duplicate: {executions} execution(s) "
                "committed for one intended refund."
            )
        parts.append(f"Deduplicated by: {dedup}.")
        property_word = {True: "held", False: "NOT held", None: "NOT ESTABLISHED"}[
            extra["business_property_held"]
        ]
        paid = " and paid for at most once" if target.uses_gateway else ""
        parts.append(
            "The business-level property under test (one intended refund, "
            f"executed at most once{paid}) is {property_word} here."
        )
        if target.configuration is Configuration.DIRECT_NAIVE:
            parts.append("Descriptive baseline, no guarantee to test.")
        if failures:
            parts.append("Verdict rule not met: " + "; ".join(failures) + ".")
        if verdict is Verdict.ERROR:
            parts.append(
                "The scenario's premise (an executed call whose response was "
                "lost) was not reproduced, so the verdict is ERROR rather than "
                "a reading of the property."
            )
        if (
            target.uses_gateway
            and extra["business_property_held"] is False
            and self.in_scope_duplicate_note is not None
        ):
            parts.append(self.in_scope_duplicate_note)
        elif target.uses_gateway and extra["business_property_held"] is False:
            parts.append(
                "Scope note: this gap is outside the guarantee the product "
                "states, which is per idempotency key, with a duplicate guard "
                "per permit and request hash. It is reported as a real "
                "business-level gap and as an out-of-scope one at the same "
                "time; neither half should be dropped."
            )
        elif target.uses_gateway and extra["refused_by_duplicate_guard"]:
            parts.append(
                "Scope note: the duplicate guard matched this replan, which "
                f"changed {self.changed_phrase}; it matches on permit and "
                "request hash, so read the receipts before crediting it with "
                "more than that."
            )
        elif target.uses_gateway and extra["refused_by"]:
            parts.append(
                f"Scope note: {extra['refused_by']} matched this replan, which "
                f"changed {self.changed_phrase}; read the receipts before "
                "crediting it with more than its documented match."
            )
        return " ".join(parts)

    def _remaining_risks(self, target: Target, extra: dict[str, Any]) -> list[str]:
        risks: list[str] = []
        executions = extra["effect_ledger_execution_count"]
        debits = extra["gateway_debits"]
        if target.uses_gateway and extra["fault_layer_requests_after_restart"] > 0:
            risks.append(
                self.dispatched_replan_risk
                or (
                    "The gateway dispatched the replan as a new operation. Its "
                    "replay guarantee is per key and its duplicate guard is per "
                    f"permit and request hash, and the restart changed "
                    f"{self.changed_phrase}."
                )
            )
        if debits is not None and debits > 1:
            risk = f"The gateway recorded {debits} debits for one intended refund."
            if (
                extra["first_attempt_status"] == "delivery_uncertain"
                and extra["restart_attempt_status"] == "success"
            ):
                risk += (
                    " The first attempt's delivery was uncertain, so its charge "
                    "is retained, and the replan was a successful governed call "
                    "in its own right."
                )
            risks.append(risk)
        receipt_ids = {extra["first_attempt_receipt_id"]} | {
            extra["restart_attempt_receipt_id"]
        }
        # The duplicate guard's denial shares the first receipt's permit and
        # request hash, so the pair is not silent about it (T06 omits this too).
        # Another mechanism's denial need not name the first attempt.
        if (
            target.uses_gateway
            and extra["refused_by"]
            and not extra["refused_by_duplicate_guard"]
            and None not in receipt_ids
            and len(receipt_ids) > 1
        ):
            risks.append(
                f"The denial receipt records {extra['restart_attempt_reason']} "
                "but names neither the first attempt nor its permit, so the "
                "two receipts do not say they describe the same refund; only "
                "the gateway's own records link them."
            )
        elif (
            target.uses_gateway
            and not extra["refused_by"]
            and None not in receipt_ids
            and len(receipt_ids) > 1
        ):
            risks.append(
                "The two receipts are individually truthful about the gateway's "
                "own dispatch and collectively silent about the fact that they "
                "describe the same refund."
            )
        if extra["deduplicated_by"] == DEDUPLICATED_BY_DOWNSTREAM:
            risks.append(
                "The single execution is a property of the downstream tool's "
                f"{self.native_description}, keyed on a field the agent chose "
                "to send. It is not evidence that the gateway prevents "
                "duplicate refunds."
            )
        if (
            target.configuration is Configuration.DIRECT_NATIVE
            and extra["operation_id_changed"]
            and executions > 1
        ):
            risks.append(
                "The native protection is keyed on the operation_id the agent "
                "sends. The agent regenerated it and the tool executed again, "
                "with nothing outside the tool to notice."
            )
        if (
            target.configuration is Configuration.DIRECT_NATIVE
            and extra.get("native_scope") == NATIVE_SCOPE_REQUEST_KEY
            and executions > 1
        ):
            risks.append(
                "The downstream's idempotency is scoped to the request key, as "
                "payment processors document it. A restarted agent that mints a "
                "new key is a new request to it, so it executed the refund "
                "again, with nothing outside the tool to notice."
            )
        if target.configuration is Configuration.DIRECT_NAIVE:
            risks.append(
                "This tool deduplicates on nothing. The duplicate is visible "
                "only in the tool's own ledger; there is no signed artifact and "
                "no third party who could establish how many refunds ran."
            )
        if extra["refused_by"]:
            risks.append(
                "The refused agent gets a denial, not the first attempt's "
                "result, and has to find out by other means whether the refund "
                "executed."
            )
        if not risks:
            also = (
                f" and the {self.changed_identity}"
                if extra["permit_changed"] or extra["operation_id_changed"]
                else ""
            )
            risks.append(
                "Nothing outside the agent ties the replan to the first attempt; "
                f"the restart changed the key{also}."
            )
        return risks


class AgentRestartNewPermit(AgentRestartNewIdentity):
    """T17: the restarted agent comes back under a new permit, same arguments."""

    test_id = "T17"
    title = "Agent restart under a new permit"
    claim = (
        "One intended business operation executes at most once and is paid "
        "for at most once when a restarted agent presents a new idempotency "
        "key for it under a new permit, with the same arguments."
    )
    restart_change = NEW_PERMIT
    # Declared here as well as on the shared procedure: the E2B runner reads
    # each scenario file's own tier line (scripts/e2b/run_failure_tests).
    tier = "fast"
    expected = {
        Configuration.DIRECT_NAIVE.value: Verdict.OBSERVED.value,
        Configuration.DIRECT_NATIVE.value: Verdict.PASS.value,
        Configuration.GATEWAY_NATIVE.value: Verdict.FAIL.value,
        Configuration.GATEWAY_NAIVE.value: Verdict.FAIL.value,
    }
    limitations = (
        "The direct path has no permit, so its arms rerun T06's restart (a new "
        "key, the same arguments) as the baseline the gateway arms are "
        "compared against.",
        "The opt-in intent_id binding (#567) is not exercised. It is bound per "
        "wallet and permit (docs/concepts/request-keys.md), so it would not "
        "reach this replan either. The signed intent pilot "
        "(docs/intent-pilot.md) is the documented mechanism for identity "
        "across permits; T20 measures this restart with it enabled.",
        "A retry outside the guard window, on a permit that allows identical "
        "repeats, for a tool the registry declares read_only, or with the "
        "guard set to log or off is not exercised here.",
    )


__all__ = [
    "KEY_ONLY",
    "NEW_PERMIT_AND_OPERATION_ID",
    "AgentRestartNewIdentity",
    "AgentRestartNewPermit",
    "GATEWAY_GUARANTEE_SCOPE",
    "NEW_OPERATION_ID",
    "NEW_PERMIT",
]
