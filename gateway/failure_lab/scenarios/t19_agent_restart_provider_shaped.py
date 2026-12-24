"""Test 19 -- Agent restart against a provider-shaped downstream."""

from __future__ import annotations

from typing import Any

from failure_lab.configurations import Configuration, Target
from failure_lab.refund_tool import NATIVE_SCOPE_REQUEST_KEY, RefundRequest
from failure_lab.scenarios.base import Verdict
from failure_lab.scenarios.t17_agent_restart_new_permit import (
    KEY_ONLY,
    AgentRestartNewIdentity,
)

#: What the payment was captured for, in minor units. The refund under test
#: is a partial one (5000, from :meth:`Scenario.refund`), so a duplicate stays
#: within the unrefunded amount and the processor's balance invariant does not
#: decide the outcome: a real processor would execute this duplicate too.
CAPTURED_AMOUNT_MINOR_UNITS = 10_000


class AgentRestartProviderShaped(AgentRestartNewIdentity):
    """T19: T06's restart, against a downstream shaped like a payment provider.

    T06 compares the gateway with the lab's best-case native baseline: a tool
    that dedupes on the business ``operation_id`` in the request body and
    never forgets it. Payment processors document something weaker. Stripe's
    API v1 scopes idempotency to the request key the caller sends and removes
    keys after at least 24 hours
    (https://docs.stripe.com/api/idempotent_requests), and a refund can return
    at most the unrefunded part of the charge
    (https://docs.stripe.com/api/refunds/create).

    This test keeps T06's restart exactly (a new key; the same permit and the
    same arguments) and reshapes the downstream in every configuration:

    * the native key is the forwarded request key (``request_key`` scope);
      the naive configurations still dedupe on nothing;
    * the payment is captured for ``CAPTURED_AMOUNT_MINOR_UNITS`` and the
      refund is a partial one, so the balance invariant allows the duplicate.

    The procedure and verdict rules are :class:`AgentRestartNewIdentity`'s.
    DO NOT edit ``expected`` to make a run look better: change it only when the
    measured behaviour changes, together with the documentation
    (tests/test_failure_lab_scenarios.py pins this).
    """

    test_id = "T19"
    title = "Agent restart against a provider-shaped downstream"
    claim = (
        "One intended business operation executes at most once and is paid "
        "for at most once when a restarted agent presents a new idempotency "
        "key for it, under the same permit with the same arguments, to a "
        "downstream whose idempotency is scoped to the request key."
    )
    restart_change = KEY_ONLY
    native_description = "request-key idempotency"
    in_scope_duplicate_note = (
        "Scope note: this replan kept the permit and the arguments, so it is "
        "inside the duplicate guard's documented match on permit and request "
        "hash. A duplicate here is a gateway regression, not an out-of-scope "
        "gap."
    )
    guarantee_scope = (
        "The gateway's documented replay guarantee is keyed on the idempotency "
        "key the caller presents. Its upstream duplicate guard, on by default "
        "for write tools (MCP_UPSTREAM_DUPLICATE_GUARD=auto), also refuses a "
        "new key when the permit and the request hash (which covers the tool, "
        "the permit and every argument) match an earlier attempt inside the "
        "guard window. This replan keeps the permit and the arguments, so it is "
        "inside that match: a duplicate behind the gateway here is a gateway "
        "regression. The direct baseline has no gateway and no product "
        "guarantee; its downstream dedupes on the request key, as payment "
        "processors document, so a new key is a new request to it."
    )
    configuration_labels = {
        Configuration.DIRECT_NATIVE: (
            "Provider-shaped native baseline (direct, downstream honors the "
            "request key)"
        ),
        Configuration.GATEWAY_NATIVE: (
            "Provider-shaped native controls + Agent Middleware"
        ),
    }
    # Declared here as well as on the shared procedure: the E2B runner reads
    # each scenario file's own tier line (scripts/e2b/run_failure_tests).
    tier = "fast"
    expected = {
        Configuration.DIRECT_NAIVE.value: Verdict.OBSERVED.value,
        Configuration.DIRECT_NATIVE.value: Verdict.FAIL.value,
        Configuration.GATEWAY_NATIVE.value: Verdict.PASS.value,
        Configuration.GATEWAY_NAIVE.value: Verdict.PASS.value,
    }
    limitations = (
        "Expected: FAIL in B only, the provider-shaped direct baseline; C and "
        "D are expected to PASS. When the rows match that, the scenario-level "
        "FAIL is the baseline's. A FAIL in C or D is a gateway result.",
        "Models the behaviour Stripe documents for API v1: idempotency scoped "
        "to the request key, and a refund capped at the unrefunded amount. Key "
        "retention never applies, because the replan arrives within seconds; "
        "a retry after the provider has dropped the key is not exercised. "
        "Stripe's API v2 keeps keys for 30 days, and other providers differ.",
        "The refund is partial (5000 of 10000 captured), so the balance "
        "invariant allows the duplicate, as a processor would. A duplicated "
        "full refund would be refused by that invariant; that case is not "
        "exercised here.",
        "The gateway result rests on the duplicate guard matching the permit "
        "and the request hash. A restart under a new permit (T17) or with a "
        "regenerated argument (T18) is not matched. The opt-in intent_id "
        "binding (#567) is not exercised.",
        "The best-case native baseline, which dedupes on the business "
        "operation_id and never forgets it, is T06's.",
    )

    async def prepare_downstream(
        self, target: Target, refund: RefundRequest
    ) -> dict[str, Any]:
        service = target.downstream.service
        captured = {refund.payment_id: CAPTURED_AMOUNT_MINOR_UNITS}
        service.shape_like_provider(
            native_scope=NATIVE_SCOPE_REQUEST_KEY, captured_amounts=captured
        )
        return {
            "native_scope": (
                service.native_scope if service.native_idempotency else None
            ),
            "native_idempotency": service.native_idempotency,
            "captured_amount_minor_units": CAPTURED_AMOUNT_MINOR_UNITS,
            "refund_amount_minor_units": refund.amount,
        }


__all__ = ["AgentRestartProviderShaped", "CAPTURED_AMOUNT_MINOR_UNITS"]
