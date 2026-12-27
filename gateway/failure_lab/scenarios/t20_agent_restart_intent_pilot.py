"""Test 20 -- Agent restart under a new permit, with the signed intent pilot."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from failure_lab.configurations import (
    GATEWAY_CONFIGURATIONS,
    Agent,
    Configuration,
    IntentSigner,
    LabEnvironment,
    Target,
)
from failure_lab.gateway import GATEWAY_TOOL_ID
from failure_lab.intent import IntentPilot, intent_hash
from failure_lab.refund_tool import RefundRequest
from failure_lab.scenarios.base import (
    ConfigurationResult,
    EventLog,
    ScenarioResult,
    Verdict,
)
from failure_lab.scenarios.t06_agent_restart_new_key import DUPLICATE_GUARD_REASON
from failure_lab.scenarios.t17_agent_restart_new_permit import (
    NEW_PERMIT,
    AgentRestartNewIdentity,
)

#: The pilot's refusal of a second dispatch for an operation it has reserved
#: (app/services/intents.py, ``reserve_intent``).
INTENT_ALREADY_USED = "intent_already_used"
PILOT = "the signed intent pilot"


class AgentRestartIntentPilot(AgentRestartNewIdentity):
    """T20: T17's restart, with the gateway's signed intent pilot enabled.

    T17 measures a restarted agent that comes back under a new permit with the
    same arguments and a new key: the default duplicate guard is per permit,
    so it misses the replan, and the gateway executes or charges it again.
    The gateway ships an opt-in answer, the signed intent pilot
    (docs/intent-pilot.md): an authorizer-signed, executor-countersigned grant
    names the business operation, and the gateway reserves the operation's
    ``intent_hash`` before the first dispatch, across keys and permits.

    Per gateway configuration this test mints an ephemeral authorizer and
    executor key pair, pins them in ``MCP_INTENT_POLICIES`` for the lab's tool
    for that configuration only, issues both permits bound to the same
    ``business_operation_id``, and signs a fresh grant for each call. The
    restart is T17's exactly.

    VERDICT RULES
    -------------
    The shared procedure's rules apply (one execution and one debit to PASS),
    plus a premise of its own: the pilot must be what was exercised. If the
    replan was stopped before dispatch for any reason other than the pilot's
    ``intent_already_used``, or no consumed binding names the first permit's
    attempt, the verdict is ERROR, so a misconfigured pilot cannot read as a
    PASS. A replan the pilot let through, with its first binding intact, is a
    FAIL.
    """

    test_id = "T20"
    title = "Agent restart under a new permit, with the signed intent pilot"
    claim = (
        "One intended business operation executes at most once and is paid "
        "for at most once when a restarted agent presents a new idempotency "
        "key for it under a new permit, with the same arguments, and the "
        "gateway's opt-in signed intent pilot is enabled for the tool."
    )
    restart_change = NEW_PERMIT
    # Declared here as well as on the shared procedure: the E2B runner reads
    # each scenario file's own tier line (scripts/e2b/run_failure_tests).
    tier = "fast"
    configurations = GATEWAY_CONFIGURATIONS
    inapplicable_reason = (
        "the signed intent pilot is a gateway extension; T17's direct arms "
        "are the baseline for this restart"
    )
    credited_refusals = {
        DUPLICATE_GUARD_REASON: "the duplicate guard",
        INTENT_ALREADY_USED: PILOT,
    }
    in_scope_duplicate_note = (
        "Scope note: the signed intent pilot was enabled for this tool, and it "
        "documents at most one dispatch per business operation across keys "
        "and permits (docs/intent-pilot.md). This replan named the same "
        "business_operation_id, so a duplicate here is a pilot regression, "
        "not an out-of-scope gap."
    )
    dispatched_replan_risk = (
        "The gateway dispatched the replan although the signed intent pilot "
        "was enabled for this tool and the grant named the same "
        "business_operation_id; the pilot documents at most one dispatch per "
        "business operation across keys and permits."
    )
    configuration_labels = {
        Configuration.GATEWAY_NATIVE: (
            "Native controls + Agent Middleware, signed intent pilot on"
        ),
        Configuration.GATEWAY_NAIVE: (
            "Agent Middleware only, signed intent pilot on (naive downstream)"
        ),
    }
    expected = {
        Configuration.DIRECT_NAIVE.value: Verdict.NOT_APPLICABLE.value,
        Configuration.DIRECT_NATIVE.value: Verdict.NOT_APPLICABLE.value,
        Configuration.GATEWAY_NATIVE.value: Verdict.PASS.value,
        Configuration.GATEWAY_NAIVE.value: Verdict.PASS.value,
    }
    guarantee_scope = (
        "With the signed intent pilot enabled for a tool "
        "(MCP_INTENT_POLICIES, off by default), the gateway reserves each "
        "business operation's intent_hash (over the pinned principal, the "
        "pinned provider target and the business_operation_id the grant names) "
        "before the first dispatch, so a later grant for the same operation "
        "cannot dispatch again, under any key or permit in the same AMW "
        "database (docs/intent-pilot.md). Without the pilot this restart is "
        "T17's: the duplicate guard is per permit and misses it. A grant that "
        "names a new business_operation_id is a new operation to the pilot."
    )
    limitations = (
        "The pilot is opt-in and off by default. With the default "
        "configuration this restart is T17's, which the gateway does not "
        "stop. Read T20 as 'with the pilot enabled', never as the default.",
        "The lab plays the authorizer, the executor and the agent, with "
        "ephemeral keys it mints per configuration. Who names the business "
        "operation is the remaining gap: a grant for a new "
        "business_operation_id is a new operation to the pilot, and that case "
        "is not exercised here.",
        "The direct configurations are not run: the pilot is a gateway "
        "extension. T17's direct native baseline, which dedupes on the "
        "business operation_id and never forgets it, also stops this restart. "
        "With the pilot on, the gateway configurations stop it too, removing "
        "T17's second charge in C and both its second execution and its "
        "second charge in D.",
        "One process, one SQLite database, the schema from create_all rather "
        "than the Alembic migrations, and the gateway's own JCS module for "
        "signing. A restart after the first grant has expired, PostgreSQL, "
        "and isolated AMW deployments (which the pilot does not coordinate) "
        "are not exercised.",
        "The independent read back does not reproduce these receipts' request "
        "hash, which the gateway extends with the pilot's intent reference.",
    )

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        self._secrets: list[str] = []
        self._pilot: IntentPilot | None = None
        self._grants: list[dict[str, Any]] = []

    async def run(
        self,
        env: LabEnvironment,
        *,
        configurations: Iterable[Configuration] | None = None,
        log: EventLog | None = None,
    ) -> ScenarioResult:
        # Secrets minted during the run go to the run's leak scan.
        self._secrets = env.scenario_secrets
        return await super().run(env, configurations=configurations, log=log)

    # -- the pilot's callers ---------------------------------------------------

    def _signer(self, target: Target, refund: RefundRequest) -> IntentSigner:
        _, tenant, _ = target.require_gateway()
        pilot = self._pilot
        if pilot is None:
            raise RuntimeError("the intent pilot is not set up for this configuration")

        def sign(permit_id: str | None, arguments: dict[str, Any]) -> str:
            if permit_id is None:
                raise RuntimeError("a signed intent needs a permit")
            signed = pilot.sign(
                wallet_id=tenant.wallet_id,
                key_id=tenant.key_id,
                permit_id=permit_id,
                business_operation_id=refund.operation_id,
                arguments=arguments,
            )
            self._secrets.extend(signed.secret_values())
            self._grants.append(signed.evidence())
            return signed.header

        return sign

    async def _operation_permit(self, target: Target, refund: RefundRequest) -> str:
        gateway, tenant, _ = target.require_gateway()
        permit = await gateway.issue_permit(
            tenant,
            max_credits=self.restart_permit_max_credits,
            business_operation_id=refund.operation_id,
        )
        return str(permit["permit_id"])

    async def first_caller(
        self, target: Target, refund: RefundRequest
    ) -> tuple[Agent, str | None]:
        permit_id = await self._operation_permit(target, refund)
        caller = target.gateway_agent(
            permit_id, intent_signer=self._signer(target, refund)
        )
        return caller, permit_id

    async def restart_caller(
        self, target: Target, refund: RefundRequest, previous_permit_id: str | None
    ) -> tuple[Agent, str | None]:
        # A permit issued after the restart, bound to the same operation, and
        # a fresh grant for it: everything the restarted agent holds is new.
        permit_id = await self._operation_permit(target, refund)
        caller = target.gateway_agent(
            permit_id, intent_signer=self._signer(target, refund)
        )
        return caller, permit_id

    # -- one configuration -----------------------------------------------------

    async def run_configuration(
        self, target: Target, log: EventLog
    ) -> ConfigurationResult:
        gateway, tenant, _ = target.require_gateway()
        if gateway.registration is None:
            raise RuntimeError("the lab's upstream tool is not registered")
        pilot = IntentPilot.create(
            tool=GATEWAY_TOOL_ID,
            registration=gateway.registration,
            principal=tenant.sponsor_wallet_id,
            provider_target=f"failure-lab-refund:{target.configuration.value}",
        )
        self._secrets.extend(pilot.secret_values())
        self._pilot = pilot
        self._grants = []
        log.emit(
            "intent_pilot.install",
            (
                "signed intent pilot enabled for this configuration only, "
                "with an ephemeral authorizer and executor"
            ),
            scenario=self.test_id,
            configuration=target.configuration.value,
            policy_fingerprint=pilot.fingerprint(),
            principal=pilot.policy["principal"],
            provider_target=pilot.policy["provider_target"],
            upstream_origin=pilot.policy["upstream_origin"],
            upstream_tool_name=pilot.policy["upstream_tool_name"],
        )
        _, refund = self.refund(f"pay_{self.test_id.lower()}")
        operation_hash = intent_hash(
            pilot.policy["principal"],
            pilot.policy["provider_target"],
            refund.operation_id,
        )
        try:
            with pilot.installed():
                result = await super().run_configuration(target, log)
                binding = await gateway.intent_binding(operation_hash)
        finally:
            self._pilot = None
        return self._judge_pilot(
            target.configuration, log, result, pilot, binding, operation_hash
        )

    def _judge_pilot(
        self,
        configuration: Configuration,
        log: EventLog,
        result: ConfigurationResult,
        pilot: IntentPilot,
        binding: dict[str, Any] | None,
        operation_hash: str,
    ) -> ConfigurationResult:
        """Apply T20's own premise: the pilot is what was exercised."""
        extra = result.extra
        first_permit = extra.get("first_permit_id")
        failures: list[str] = []
        if binding is None:
            failures.append("no intent binding was reserved for the operation")
        else:
            if not binding["consumed"]:
                failures.append("the intent binding was never consumed")
            if binding["attempt_permit_id"] != first_permit:
                failures.append(
                    "the intent binding does not name the first permit's attempt"
                )
            if binding["policy_fingerprint"] != pilot.fingerprint():
                failures.append("the intent binding names another policy")
        stopped_elsewhere = (
            extra.get("deduplicated_by") == "gateway"
            and extra.get("refused_by") != PILOT
        )
        if stopped_elsewhere:
            failures.append(
                "the replan was stopped before dispatch, but not by the pilot "
                f"(reason {extra.get('restart_attempt_reason')})"
            )
        exercised = not failures
        extra.update(
            {
                "intent_pilot_exercised": exercised,
                "intent_pilot_failures": failures,
                "intent_policy": {
                    "tool": pilot.tool,
                    "policy_fingerprint": pilot.fingerprint(),
                    **{
                        key: value
                        for key, value in pilot.policy.items()
                        if key not in ("public_key", "executor_public_key")
                    },
                },
                "intent_hash": operation_hash,
                "intent_grants": list(self._grants),
                "intent_binding": binding,
                "refused_by_intent_pilot": extra.get("refused_by") == PILOT,
            }
        )
        if not exercised and result.verdict in (Verdict.PASS, Verdict.FAIL):
            result.verdict = Verdict.ERROR
            result.observation += (
                " The signed intent pilot was not what this run exercised ("
                + "; ".join(failures)
                + "), so the verdict is ERROR rather than a reading of the pilot."
            )
        log.emit(
            "intent_pilot.verdict",
            (
                f"{configuration.value}: pilot exercised={exercised}, "
                f"verdict {result.verdict.value}"
            ),
            scenario=self.test_id,
            configuration=configuration.value,
            intent_pilot_exercised=exercised,
            intent_pilot_failures=failures,
            intent_binding=binding,
        )
        return result


__all__ = ["AgentRestartIntentPilot", "INTENT_ALREADY_USED"]
