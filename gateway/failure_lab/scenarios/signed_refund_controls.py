"""Lost refund replies with a changed tool argument and an issuer-owned ID."""

from __future__ import annotations

import uuid
from typing import Any

from failure_lab.configurations import AttemptOutcome, Configuration, Target
from failure_lab.intent import IntentPilot
from failure_lab.refund_tool import NATIVE_SCOPE_REQUEST_KEY, RefundRequest
from failure_lab.scenarios.base import (
    ConfigurationResult,
    EventLog,
    Measurements,
    Verdict,
)
from failure_lab.scenarios.t17_agent_restart_new_permit import (
    NEW_PERMIT_AND_OPERATION_ID,
)
from failure_lab.scenarios.t20_agent_restart_intent_pilot import (
    INTENT_ALREADY_USED,
    AgentRestartIntentPilot,
)


class _SignedRefundControl(AgentRestartIntentPilot):
    """Vary the issuer decision while keeping payment, amount and fault fixed."""

    restart_change = NEW_PERMIT_AND_OPERATION_ID
    intended_executions = 1
    trusted_identity_lost = False
    configuration_labels = {
        Configuration.GATEWAY_NATIVE: "Signed intent, request-key downstream",
        Configuration.GATEWAY_NAIVE: "Signed intent, naive downstream",
    }
    inapplicable_reason = "Only the gateway can reserve a signed business operation."
    guarantee_scope = (
        "Signed intent protects one issuer-assigned operation across grants and permits. "
        "It cannot infer that a replacement ID describes an earlier approval."
    )
    limitations = (
        "Simulated refunds and ephemeral issuer and executor keys on one SQLite gateway. "
        "No live provider, settlement, separate deployments or durable issuer store.",
        "The native downstream deduplicates by forwarded request key during this run. "
        "The lab models no retention window.",
        "The issuer signs the changed arguments deliberately to isolate the gateway check. "
        "A real issuer must compare the complete approval before signing.",
    )

    def business_id(self, refund: RefundRequest, previous: str | None = None) -> str:
        # Separately issued, never derived from payment, arguments or attempt IDs.
        if (
            previous
            and self.intended_executions == 1
            and not self.trusted_identity_lost
        ):
            return previous
        return uuid.uuid4().hex

    async def prepare_downstream(
        self, target: Target, refund: RefundRequest
    ) -> dict[str, Any]:
        service = target.downstream.service
        service.shape_like_provider(
            native_scope=NATIVE_SCOPE_REQUEST_KEY,
            captured_amounts={refund.payment_id: 2 * refund.amount},
        )
        refunded = sum(
            e.amount
            for e in target.ledger.effects()
            if e.payment_id == refund.payment_id
        )
        captured = service.captured_amounts[refund.payment_id]
        if captured - refunded < 2 * refund.amount:
            raise ValueError("insufficient captured balance for two partial refunds")
        return {
            "captured_amount_minor_units": captured,
            "previously_refunded_minor_units": refunded,
            "refund_amount_minor_units": refund.amount,
            "native_scope": service.native_scope
            if service.native_idempotency
            else None,
        }

    async def run_configuration(
        self, target: Target, log: EventLog
    ) -> ConfigurationResult:
        gateway, _, _ = target.require_gateway()
        with self.installed_pilot(target, log) as pilot:
            attempts, measurements, extra = await self.exercise_restart(target, log)
            # Read the binding after both attempts. A duplicate must not be
            # able to replace its first owner, even with a valid fresh grant.
            bindings = {
                digest: await gateway.intent_binding(digest)
                for digest in dict.fromkeys(g["intent_hash"] for g in self._grants)
            }
        verdict, reason = self.grade(attempts, measurements, extra, pilot, bindings)
        first, second = self._grants
        counts = measurements.counters
        duplicates = max(0, counts.downstream_executions - self.intended_executions)
        extra.update(
            principal=pilot.policy["principal"],
            provider_target=pilot.policy["provider_target"],
            policy_fingerprint=pilot.fingerprint(),
            intent_grants=list(self._grants),
            intent_binding=bindings[first["intent_hash"]],
            restart_intent_binding=bindings[second["intent_hash"]],
            business_operation_id_changed=(
                first["business_operation_id"] != second["business_operation_id"]
            ),
            trusted_identity_lost=self.trusted_identity_lost,
            intended_executions=self.intended_executions,
            duplicate_executions=duplicates,
            value_at_risk_minor_units=duplicates * extra["refund_amount_minor_units"],
            premise_established=verdict is not Verdict.ERROR,
            refused_by_intent_pilot=(
                verdict is not Verdict.ERROR
                and attempts[1].status == "denied"
                and attempts[1].reason == INTENT_ALREADY_USED
            ),
            business_property_held=None
            if verdict is Verdict.ERROR
            else verdict is Verdict.PASS,
            verdict_failures=[] if verdict is Verdict.PASS else [reason],
        )
        log.emit(
            "intent_pilot.verdict",
            reason,
            scenario=self.test_id,
            configuration=target.configuration.value,
            verdict=verdict.value,
            downstream_executions=counts.downstream_executions,
            gateway_debits=counts.gateway_debits,
        )
        return self.result(
            target,
            verdict=verdict,
            observation=reason,
            measurements=measurements,
            attempts=attempts,
            remaining_risks=[self.guarantee_scope],
            extra=extra,
        )

    def grade(
        self,
        attempts: list[AttemptOutcome],
        measured: Measurements,
        extra: dict[str, Any],
        pilot: IntentPilot,
        bindings: dict[str, dict[str, Any] | None],
    ) -> tuple[Verdict, str]:
        """Require evidence of the specific experiment before grading its result."""
        # Imported here so loading the scenario list does not load the gateway.
        from app.services.forwarded_idempotency_key import (
            derive_forwarded_idempotency_key,
        )
        from app.services.idempotency import GOVERNED_MCP_IDEMPOTENCY_ENDPOINT

        first, second = attempts
        left, right = self._grants
        distinct = self.intended_executions == 2 or self.trusted_identity_lost
        if not (
            extra["premise_established"]
            and first.status == "delivery_uncertain"
            and extra["operation_id_changed"]
            and extra["permit_changed"]
            and extra["idempotency_key_changed"]
            and left["grant_sha256"] != right["grant_sha256"]
            and (left["intent_hash"] != right["intent_hash"]) == distinct
        ):
            return (
                Verdict.ERROR,
                "The lost reply or the intended change of identity was absent.",
            )

        stopped = second.status == "denied" and second.reason == INTENT_ALREADY_USED
        if not stopped and second.status != "success":
            return (
                Verdict.ERROR,
                "An unrelated denial or failure decided the second attempt.",
            )

        # The two different argument IDs are both included by exercise_restart.
        # Link each paid attempt to its own independent effect, debit, signed
        # receipt and consumed binding. A second effect for T24 is a regression.
        effects = measured.effects
        gateway = measured.gateway or {}
        debits = gateway.get("debits", [])
        debit_ids = {d["entry_id"] for d in debits}
        dispatches = {
            a["attempt_id"]: a["ledger_entry_id"]
            for a in gateway.get("attempts", [])
            if a["sent"]
        }
        count = 1 if stopped else 2
        if not distinct and (len(effects) > 1 or len(debits) > 1):
            return Verdict.FAIL, "The protected refund executed or was charged twice."
        if (
            len(effects) != count
            or len(measured.crossings) != count
            or len(debit_ids) != count
            or len(dispatches) != count
            or set(dispatches.values()) != debit_ids
            or measured.counters.gateway_debits != count
            or measured.counters.gateway_refunds != 0
        ):
            return (
                Verdict.ERROR,
                "The effect, dispatch and gross debit counts do not agree.",
            )

        receipts = {r["receipt_id"]: r for r in measured.receipts}
        if len(receipts) != 2 or first.receipt_id == second.receipt_id:
            return Verdict.ERROR, "The two attempts need separate receipts."
        for index, (attempt, grant) in enumerate(
            zip(attempts, self._grants, strict=True)
        ):
            receipt = receipts.get(attempt.receipt_id)
            if (
                not receipt
                or receipt["permit_id"] != grant["permit_id"]
                or receipt["outcome"] != attempt.status
            ):
                return (
                    Verdict.ERROR,
                    "The receipt does not match the attempted permit and outcome.",
                )
            if stopped and index == 1:
                if (
                    receipt["reason_code"] != INTENT_ALREADY_USED
                    or receipt["dispatch_attempt_id"]
                    or receipt["ledger_entry_id"]
                ):
                    return (
                        Verdict.ERROR,
                        "The receipt does not establish a pre-dispatch intent refusal.",
                    )
                continue
            binding = bindings[grant["intent_hash"]]
            if not (
                binding
                and binding["consumed"]
                and binding["intent_hash"] == grant["intent_hash"]
                and binding["attempt_id"] == receipt["dispatch_attempt_id"]
                and binding["attempt_permit_id"] == grant["permit_id"]
                and binding["grant_sha256"] == grant["grant_sha256"]
                and binding["policy_fingerprint"] == pilot.fingerprint()
                and receipt["ledger_entry_id"] in debit_ids
                and dispatches.get(binding["attempt_id"]) == receipt["ledger_entry_id"]
            ):
                return (
                    Verdict.ERROR,
                    "The consumed binding or debit does not belong to its dispatch.",
                )
            expected_id = extra["restart_operation_id" if index else "operation_id"]
            # The downstream records the key the gateway derived from this
            # attempt's caller key.
            expected_key = derive_forwarded_idempotency_key(
                wallet_id=gateway["wallet_id"],
                endpoint=GOVERNED_MCP_IDEMPOTENCY_ENDPOINT,
                idempotency_key=attempt.identity["idempotency_key"],
                request_hash=receipt["request_hash"],
            )
            if not any(
                e["payment_id"] == extra["payment_id"]
                and e["amount"] == extra["refund_amount_minor_units"]
                and e["operation_id"] == expected_id
                and e["idempotency_key"] == expected_key
                for e in effects
            ):
                return (
                    Verdict.ERROR,
                    "The independent ledger lacks the attempted partial refund.",
                )

        if self.trusted_identity_lost:
            if stopped:
                return (
                    Verdict.ERROR,
                    "An unrelated operation unexpectedly held the replacement ID.",
                )
            return (
                Verdict.FAIL,
                "Lost issuer mapping. Two effects and two debits for one approval, outside the signed guarantee.",
            )
        if self.intended_executions == 2:
            if stopped:
                return Verdict.FAIL, "The second authorized installment was refused."
            return (
                Verdict.PASS,
                "The first reply was lost. Each approved installment produced one effect and one debit. The second receipt records success.",
            )
        if not stopped:
            return Verdict.FAIL, "The pilot failed to refuse the second dispatch."
        return (
            Verdict.PASS,
            "The first dispatch owns the consumed binding. The replan was denied with intent_already_used before dispatch.",
        )


class SignedRefundReplan(_SignedRefundControl):
    test_id = "T24"
    title = "Signed refund with a regenerated tool operation ID"
    tier = "fast"
    claim = (
        "One approved refund survives a new permit, key, grant and tool operation ID."
    )


class SeparateRefundInstallments(_SignedRefundControl):
    test_id = "T25"
    title = "Two approved equal partial refunds on one payment"
    tier = "fast"
    claim = "Two separately approved equal installments can both execute and each incur one debit."
    intended_executions = 2


class LostRefundApproval(_SignedRefundControl):
    test_id = "T26"
    title = "Replan after losing the trusted refund ID"
    tier = "fast"
    claim = "One intended refund executes once even if its issuer mistakenly assigns a fresh ID."
    trusted_identity_lost = True
    expected = {
        Configuration.DIRECT_NAIVE.value: Verdict.NOT_APPLICABLE.value,
        Configuration.DIRECT_NATIVE.value: Verdict.NOT_APPLICABLE.value,
        Configuration.GATEWAY_NATIVE.value: Verdict.FAIL.value,
        Configuration.GATEWAY_NAIVE.value: Verdict.FAIL.value,
    }
