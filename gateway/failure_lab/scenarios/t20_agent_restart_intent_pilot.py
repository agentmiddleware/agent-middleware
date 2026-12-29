"""Test 20 -- Agent restart under a new permit, with the signed intent pilot."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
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
from failure_lab.identity import OperationIdentity
from failure_lab.intent import IntentPilot, intent_hash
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
    plus proof of the pilot's own ``intent_already_used`` refusal and a
    consumed binding for the first grant and dispatch. Missing proof is an
    ERROR. A repeat execution or charge with the first binding intact is a FAIL.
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
        "The pilot is opt-in and off by default. T20 measures only the "
        "configuration with the pilot enabled.",
        "The lab plays the authorizer, the executor and the agent, with "
        "ephemeral keys it mints per configuration. Who names the business "
        "operation is the remaining gap: a grant for a new "
        "business_operation_id is a new operation to the pilot, and that case "
        "is not exercised here.",
        "T17 exercises the direct baselines separately. T20 checks whether "
        "the pilot refuses a second dispatch in each gateway configuration.",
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

    def _signer(self, target: Target, identity: OperationIdentity) -> IntentSigner:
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
                business_operation_id=identity.business_operation_id,
                arguments=arguments,
            )
            self._secrets.extend(signed.secret_values())
            # Validate the exact signed arguments, even when the second grant
            # is expected to be refused before a new binding is written.
            from app.services.intents import verify_intent

            verified = verify_intent(
                header=signed.header,
                tool_name=pilot.tool,
                wallet_id=tenant.wallet_id,
                key_id=tenant.key_id,
                permit_id=permit_id,
                arguments=arguments,
            )
            if (
                verified is None
                or verified.business_operation_id != identity.business_operation_id
                or verified.authorization_hash != signed.authorization_hash
                or verified.intent_hash != signed.intent_hash
            ):
                raise ValueError("the grant does not match the attempted operation")
            self._grants.append(signed.evidence())
            return signed.header

        return sign

    async def _operation_permit(
        self, target: Target, identity: OperationIdentity
    ) -> str:
        gateway, tenant, _ = target.require_gateway()
        permit = await gateway.issue_permit(
            tenant,
            max_credits=self.restart_permit_max_credits,
            business_operation_id=identity.business_operation_id,
        )
        return str(permit["permit_id"])

    async def first_caller(
        self, target: Target, identity: OperationIdentity
    ) -> tuple[Agent, str | None]:
        permit_id = await self._operation_permit(target, identity)
        caller = target.gateway_agent(
            permit_id, intent_signer=self._signer(target, identity)
        )
        return caller, permit_id

    async def restart_caller(
        self,
        target: Target,
        identity: OperationIdentity,
        previous_permit_id: str | None,
    ) -> tuple[Agent, str | None]:
        # A permit issued after the restart, bound to the same operation, and
        # a fresh grant for it: everything the restarted agent holds is new.
        permit_id = await self._operation_permit(target, identity)
        caller = target.gateway_agent(
            permit_id, intent_signer=self._signer(target, identity)
        )
        return caller, permit_id

    # -- one configuration -----------------------------------------------------

    @contextmanager
    def installed_pilot(self, target: Target, log: EventLog) -> Iterator[IntentPilot]:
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
        try:
            with pilot.installed():
                yield pilot
        finally:
            self._pilot = None

    async def run_configuration(
        self, target: Target, log: EventLog
    ) -> ConfigurationResult:
        gateway, _, _ = target.require_gateway()
        with self.installed_pilot(target, log) as pilot:
            result = await super().run_configuration(target, log)
            operation_hash = intent_hash(
                pilot.policy["principal"],
                pilot.policy["provider_target"],
                result.attempts[0]["identity"]["business_operation_id"],
            )
            binding = await gateway.intent_binding(operation_hash)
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
        restart_permit = extra.get("restart_permit_id")
        receipts = {r["receipt_id"]: r for r in result.receipts}
        first = receipts.get(extra.get("first_attempt_receipt_id"))
        second = receipts.get(extra.get("restart_attempt_receipt_id"))
        failures: list[str] = []
        if not (
            len(self._grants) == 2
            and self._grants[0]["permit_id"] == first_permit
            and self._grants[1]["permit_id"] == restart_permit
            and first_permit != restart_permit
            and self._grants[0]["grant_sha256"] != self._grants[1]["grant_sha256"]
            and all(g["intent_hash"] == operation_hash for g in self._grants)
        ):
            failures.append(
                "two fresh grants for the same operation were not established"
            )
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
            if (
                not self._grants
                or binding["grant_sha256"] != self._grants[0]["grant_sha256"]
                or binding["intent_hash"] != operation_hash
            ):
                failures.append("the binding does not match the first grant")
            if not (
                first
                and first["permit_id"] == first_permit
                and first["outcome"] == "delivery_uncertain"
                and binding["attempt_id"]
                and binding["attempt_id"] == first["dispatch_attempt_id"]
            ):
                failures.append("the binding does not match the first dispatch receipt")
        refused = bool(
            extra.get("deduplicated_by") == "gateway"
            and extra.get("refused_by") == PILOT
            and extra.get("restart_attempt_reason") == INTENT_ALREADY_USED
            and second
            and second["permit_id"] == restart_permit
            and second["outcome"] == "denied"
            and second["reason_code"] == INTENT_ALREADY_USED
            and second["dispatch_attempt_id"] is None
            and second["ledger_entry_id"] is None
        )
        if not refused and (
            result.verdict == Verdict.PASS or extra.get("deduplicated_by") == "gateway"
        ):
            failures.append(
                "the pilot's pre-dispatch refusal was not established "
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
                "refused_by_intent_pilot": refused,
            }
        )
        if not exercised and result.verdict in (Verdict.PASS, Verdict.FAIL):
            result.verdict = Verdict.ERROR
            extra["premise_established"] = False
            extra["business_property_held"] = None
            result.observation = (
                "The signed intent pilot verdict is ERROR. " + ". ".join(failures)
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
