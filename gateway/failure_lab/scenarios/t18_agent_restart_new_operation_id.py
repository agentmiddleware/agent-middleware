"""Test 18 -- Agent restart with a regenerated operation id."""

from __future__ import annotations

from failure_lab.configurations import Configuration
from failure_lab.scenarios.base import Verdict
from failure_lab.scenarios.t17_agent_restart_new_permit import (
    NEW_OPERATION_ID,
    AgentRestartNewIdentity,
)


class AgentRestartNewOperationId(AgentRestartNewIdentity):
    """T18: the restarted agent keeps its permit and regenerates its operation_id.

    The procedure is T17's (see :class:`AgentRestartNewIdentity`); only the
    identity the agent loses besides its key differs. Having lost its state,
    the agent mints a new operation_id for the same payment, customer and
    amount. The request hash covers every argument, so the duplicate guard
    does not match it, and the native downstream, which deduplicates on
    operation_id, does not either.
    """

    test_id = "T18"
    title = "Agent restart with a regenerated operation id"
    claim = (
        "One intended business operation executes at most once and is paid "
        "for at most once when a restarted agent presents a new idempotency "
        "key for it under the same permit, with a regenerated operation id."
    )
    restart_change = NEW_OPERATION_ID
    # Declared here as well as on the shared procedure: the E2B runner reads
    # each scenario file's own tier line (scripts/e2b/run_failure_tests).
    tier = "fast"
    expected = {
        Configuration.DIRECT_NAIVE.value: Verdict.OBSERVED.value,
        Configuration.DIRECT_NATIVE.value: Verdict.FAIL.value,
        Configuration.GATEWAY_NATIVE.value: Verdict.FAIL.value,
        Configuration.GATEWAY_NAIVE.value: Verdict.FAIL.value,
    }
    limitations = (
        "The restarted agent keeps the payment, customer and amount and "
        "regenerates only the operation_id. Any other changed argument also "
        "changes the request hash and is not separately exercised.",
        "The opt-in intent_id binding (#567) is not exercised. An agent that "
        "kept a stable intent_id and sent the regenerated request under the "
        "same permit would be refused with intent_id_reused "
        "(docs/concepts/request-keys.md); one that regenerated its intent_id "
        "along with the operation_id would not be caught.",
        "The direct native downstream deduplicates on operation_id, as a "
        "correctly built tool does. A provider whose idempotency is keyed on "
        "the key alone, with a retention window, is a different baseline and "
        "is not modelled here.",
        "A retry outside the guard window, on a permit that allows identical "
        "repeats, for a tool the registry declares read_only, or with the "
        "guard set to log or off is not exercised here.",
    )


__all__ = ["AgentRestartNewOperationId"]
