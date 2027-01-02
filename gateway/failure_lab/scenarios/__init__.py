"""The P0 scenario suite.

Each module holds one scenario: its identity, the claim it tests, the
configurations it runs against, and the verdict expected of each of them. The
``expected`` map encodes the guarantee the product *documents*. A run that
disagrees with it is a finding to report, never a reason to edit the map.
"""

from __future__ import annotations

from failure_lab.scenarios.base import (
    ConfigurationResult,
    Counters,
    EventLog,
    Measurements,
    Scenario,
    ScenarioResult,
    Verdict,
)
from failure_lab.scenarios.signed_refund_controls import (
    LostRefundApproval,
    SeparateRefundInstallments,
    SignedRefundReplan,
)
from failure_lab.scenarios.t01_concurrent_identical_retry import (
    ConcurrentIdenticalRetry,
)
from failure_lab.scenarios.t02_same_key_different_arguments import (
    SameKeyDifferentArguments,
)
from failure_lab.scenarios.t03_execute_then_lose_response import ExecuteThenLoseResponse
from failure_lab.scenarios.t04_crash_before_dispatch import CrashBeforeDispatch
from failure_lab.scenarios.t05_crash_after_dispatch import CrashAfterDispatch
from failure_lab.scenarios.t06_agent_restart_new_key import AgentRestartNewKey
from failure_lab.scenarios.t07_concurrent_budget_race import ConcurrentBudgetRace
from failure_lab.scenarios.t08_permit_revocation_race import PermitRevocationRace
from failure_lab.scenarios.t09_forbidden_parameter import ForbiddenParameter
from failure_lab.scenarios.t10_receipt_tampering import ReceiptTampering
from failure_lab.scenarios.t11_database_restart import DatabaseRestart
from failure_lab.scenarios.t12_cache_failure import CacheFailure
from failure_lab.scenarios.t13_retention_expiration import RetentionExpiration
from failure_lab.scenarios.t14_standard_mcp_client import StandardMcpClient
from failure_lab.scenarios.t15_success_without_effect import SuccessWithoutEffect
from failure_lab.scenarios.t16_replayed_success_without_effect import (
    ReplayedSuccessWithoutEffect,
)
from failure_lab.scenarios.t17_agent_restart_new_permit import AgentRestartNewPermit
from failure_lab.scenarios.t18_agent_restart_new_operation_id import (
    AgentRestartNewOperationId,
)
from failure_lab.scenarios.t19_agent_restart_provider_shaped import (
    AgentRestartProviderShaped,
)
from failure_lab.scenarios.t20_agent_restart_intent_pilot import AgentRestartIntentPilot
from failure_lab.scenarios.t21_unkeyed_mcp_reissue import UnkeyedMcpReissue
from failure_lab.scenarios.t22_unkeyed_mcp_reissue_after_uncertain import (
    UnkeyedMcpReissueAfterUncertain,
)
from failure_lab.scenarios.t23_same_key_different_payment import SameKeyDifferentPayment

SCENARIO_CLASSES: tuple[type[Scenario], ...] = (
    ConcurrentIdenticalRetry,
    SameKeyDifferentArguments,
    ExecuteThenLoseResponse,
    CrashBeforeDispatch,
    CrashAfterDispatch,
    AgentRestartNewKey,
    ConcurrentBudgetRace,
    PermitRevocationRace,
    ForbiddenParameter,
    ReceiptTampering,
    DatabaseRestart,
    CacheFailure,
    RetentionExpiration,
    StandardMcpClient,
    SuccessWithoutEffect,
    ReplayedSuccessWithoutEffect,
    AgentRestartNewPermit,
    AgentRestartNewOperationId,
    AgentRestartProviderShaped,
    AgentRestartIntentPilot,
    UnkeyedMcpReissue,
    UnkeyedMcpReissueAfterUncertain,
    SameKeyDifferentPayment,
    SignedRefundReplan,
    SeparateRefundInstallments,
    LostRefundApproval,
)

SCENARIOS_BY_ID: dict[str, type[Scenario]] = {
    scenario.test_id: scenario for scenario in SCENARIO_CLASSES
}

#: Scenarios cheap enough to run on every pull request (CI's fast-tier step).
FAST_SCENARIO_IDS = tuple(
    scenario.test_id for scenario in SCENARIO_CLASSES if scenario.tier == "fast"
)
#: Scenarios reserved for pushes to main (CI's slow-tier step).
SLOW_SCENARIO_IDS = tuple(
    scenario.test_id for scenario in SCENARIO_CLASSES if scenario.tier == "slow"
)


def get_scenario(test_id: str, **options: object) -> Scenario:
    """Instantiate one scenario by its test id (case-insensitive)."""
    try:
        scenario_class = SCENARIOS_BY_ID[test_id.upper()]
    except KeyError:
        known = ", ".join(sorted(SCENARIOS_BY_ID))
        raise KeyError(f"unknown scenario {test_id!r}; known ids: {known}") from None
    return scenario_class(**options)


def select_scenarios(
    test_ids: object = None, *, tier: str | None = None, **options: object
) -> list[Scenario]:
    """Instantiate a selection of scenarios by id and/or tier."""
    if test_ids:
        chosen = [get_scenario(str(test_id), **options) for test_id in test_ids]  # type: ignore[union-attr]
    else:
        chosen = [scenario_class(**options) for scenario_class in SCENARIO_CLASSES]
    if tier is not None:
        chosen = [scenario for scenario in chosen if scenario.tier == tier]
    return chosen


__all__ = [
    "ConfigurationResult",
    "Counters",
    "EventLog",
    "FAST_SCENARIO_IDS",
    "Measurements",
    "SCENARIOS_BY_ID",
    "SCENARIO_CLASSES",
    "SLOW_SCENARIO_IDS",
    "Scenario",
    "ScenarioResult",
    "Verdict",
    "get_scenario",
    "select_scenarios",
]
