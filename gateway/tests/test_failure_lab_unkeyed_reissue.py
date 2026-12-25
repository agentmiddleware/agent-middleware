"""T21's wire recorder, preconditions and verdict rules, without a gateway.

The end-to-end run is the fast tier's (``python -m failure_lab run --tier
fast`` in CI); these tests pin the rules that decide its verdict, so a broken
harness reads as ERROR and a gateway that runs the re-issue again reads as
FAIL. Inputs are counts, comparisons and client-chosen values only: the judge
never handles a product record.
"""

from __future__ import annotations

import dataclasses
import inspect
import re

import httpx
import pytest

from failure_lab.gateway import GatewayUnderTest
from failure_lab.scenarios.t21_unkeyed_mcp_reissue import UnkeyedMcpReissue

Observed = UnkeyedMcpReissue.Observed

_API_KEY_VALUE = "test-supplied-api-key-value-0001"


def _wire() -> UnkeyedMcpReissue.Wire:
    scenario = UnkeyedMcpReissue
    return scenario.Wire(
        receipt_meta_key=scenario.receipt_meta_key,
        idempotency_meta_key=scenario.idempotency_meta_key,
        permit_meta_key=scenario.permit_meta_key,
    )


def _call(
    jsonrpc_id: int, *, params: dict | None = None, headers: dict | None = None
) -> httpx.Request:
    body = {
        "jsonrpc": "2.0",
        "id": jsonrpc_id,
        "method": "tools/call",
        "params": {
            "name": "refund",
            "arguments": {"operation_id": "refund:pay_t21", "amount": 5000},
            **(params or {}),
        },
    }
    return httpx.Request(
        "POST",
        "http://gateway.test/mcp",
        json=body,
        headers={"X-API-Key": _API_KEY_VALUE, **(headers or {})},
    )


def _held() -> Observed:
    """An observation in which every premise and every guarantee held."""
    return Observed(
        tool_listed=True,
        keyed_calls=0,
        call_ids=(2, 3),
        first_call="abandoned",
        first_refusal_code=None,
        first_refusal_message=None,
        executions_at_reissue=1,
        crossings_at_reissue=0,
        plan_applied=1,
        sent_attempts_at_reissue=1,
        receipts_at_reissue=0,
        reissue_lead_ms=1050.0,
        delayed_crossings=1,
        uncertain_outcome=False,
        reissue_status="success",
        reissue_is_error=False,
        reissue_receipt_matches=True,
        late_answer_seen=True,
        late_answer_matches=True,
        executions=1,
        crossings=1,
        reached_tool=1,
        sent_attempts=1,
        debits=1,
        refunds=0,
        receipt_outcomes=("success",),
        permits_minted=1,
        receipt_permit_matches=True,
        new_records=1,
        derived_records=1,
        records_completed=True,
        forwarded_key_matches_record=True,
        control_executions=1,
        control_crossings=1,
        control_success=True,
        control_receipt_distinct=True,
        control_record_distinct=True,
    )


# -- the wire recorder ---------------------------------------------------------


def test_an_unkeyed_call_is_recorded_with_its_id_and_no_key():
    wire = _wire()
    entry = wire.describe_request(_call(3), at_ms=0.0)
    assert entry["method"] == "tools/call"
    assert entry["jsonrpc_id"] == 3
    assert entry["operation_id"] == "refund:pay_t21"
    for source in (
        "key_header",
        "meta_key",
        "mcp_context",
        "permit_reference",
        "intent_header",
    ):
        assert entry[source] is False, source


@pytest.mark.parametrize(
    ("change", "flag"),
    [
        ({"headers": {"Idempotency-Key": "client-chosen-key-1"}}, "key_header"),
        (
            {
                "params": {
                    "_meta": {
                        "io.agentmiddleware/idempotency_key": "client-chosen-key-1"
                    }
                }
            },
            "meta_key",
        ),
        (
            {"params": {"mcpContext": {"idempotency_key": "client-chosen-key-1"}}},
            "mcp_context",
        ),
        (
            {"params": {"_meta": {"io.agentmiddleware/permit_id": "client-chosen"}}},
            "permit_reference",
        ),
        (
            {"params": {"mcpContext": {"permit_id": "client-chosen"}}},
            "permit_reference",
        ),
        ({"headers": {"X-AMW-Intent": "client-chosen"}}, "intent_header"),
    ],
)
def test_every_key_source_the_gateway_reads_is_flagged(change, flag):
    """Any of these disables the derived key, so the run must not count."""
    wire = _wire()
    wire.entries.append(wire.describe_request(_call(2, **change), at_ms=0.0))
    assert wire.entries[0][flag] is True
    assert wire.keyed_calls() == 1


def test_a_null_meta_key_counts_as_absent_as_the_gateway_reads_it():
    entry = _wire().describe_request(
        _call(2, params={"_meta": {"io.agentmiddleware/idempotency_key": None}}),
        at_ms=0.0,
    )
    assert entry["meta_key"] is False


def test_the_recorder_never_keeps_a_header_value():
    wire = _wire()
    wire.entries.append(
        wire.describe_request(
            _call(2, headers={"Idempotency-Key": "client-chosen-key-1"}), at_ms=0.0
        )
    )
    text = repr(wire.entries)
    assert _API_KEY_VALUE not in text
    assert "client-chosen-key-1" not in text


def test_answers_are_matched_to_requests_by_jsonrpc_id():
    wire = _wire()
    wire.entries.append(wire.describe_request(_call(2), at_ms=0.0))
    request = _call(3)
    response = httpx.Response(
        200,
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "error": {"code": -32005, "message": "idempotency_in_progress"},
        },
        request=request,
    )
    wire.entries.append(wire.describe_response(response, at_ms=1.0))
    assert wire.answer_for(2) is None
    answer = wire.answer_for(3)
    assert answer is not None
    assert answer["error_code"] == -32005
    assert answer["error_message"] == "idempotency_in_progress"
    assert [call["jsonrpc_id"] for call in wire.calls_for("refund:pay_t21")] == [2]


# -- preconditions ---------------------------------------------------------------


def _preconditions(**changes) -> list[str]:
    values = {
        "window_seconds": 120,
        "minimum_window_seconds": UnkeyedMcpReissue.minimum_window_seconds,
        "tool_registered": True,
        "tool_read_only": False,
        "delay_seconds": UnkeyedMcpReissue.delay_ms / 1000,
        "call_timeout_seconds": 2.0,
        "timeout_margin_seconds": UnkeyedMcpReissue.timeout_margin_seconds,
        "abandon_after_seconds": UnkeyedMcpReissue.abandon_after_seconds,
        "in_progress_wait_seconds": 40.0,
        "wait_margin_seconds": UnkeyedMcpReissue.wait_margin_seconds,
        "reissue_timeout_seconds": UnkeyedMcpReissue.reissue_timeout_seconds,
    }
    values.update(changes)
    return UnkeyedMcpReissue.preconditions(**values)


def test_the_defaults_satisfy_the_preconditions_with_the_lab_timeouts():
    assert _preconditions() == []


@pytest.mark.parametrize(
    "changes",
    [
        {"window_seconds": 0},
        {"window_seconds": 10},
        {"tool_registered": False},
        {"tool_read_only": True},
        {"delay_seconds": 1.6},
        {"delay_seconds": 2.5},
        {"abandon_after_seconds": 1.2},
        {"in_progress_wait_seconds": 3.0},
        {"reissue_timeout_seconds": 40.0},
    ],
)
def test_a_configuration_that_cannot_be_the_scenario_is_refused_before_any_request(
    changes,
):
    assert _preconditions(**changes)


# -- the verdict -----------------------------------------------------------------


def test_the_held_observation_passes():
    assert UnkeyedMcpReissue.judge(_held()) == ([], [])


@pytest.mark.parametrize(
    "changes",
    [
        {"tool_listed": False},
        {"keyed_calls": 1},
        {"call_ids": (2,)},
        {"call_ids": (2, 2)},
        {"call_ids": (2, None)},
        {"first_call": "answered"},
        {"reissue_status": "timeout"},
        {"executions_at_reissue": 0},
        {"crossings_at_reissue": 1},
        {"plan_applied": 0},
        {"sent_attempts_at_reissue": 0},
        {"receipts_at_reissue": 1},
        {"reissue_lead_ms": -5.0},
        {"delayed_crossings": 0},
        {"uncertain_outcome": True},
    ],
)
def test_a_run_that_did_not_measure_the_scenario_is_an_error(changes):
    """A broken harness must not match the expected PASS, nor read as FAIL."""
    premise, failures = UnkeyedMcpReissue.judge(dataclasses.replace(_held(), **changes))
    assert premise
    assert failures == []


@pytest.mark.parametrize(
    "changes",
    [
        {"executions": 2},
        {"crossings": 2, "reached_tool": 2},
        {"sent_attempts": 2},
        {"debits": 2},
        {"refunds": 1},
        {"receipt_outcomes": ("success", "success")},
        {"receipt_outcomes": ()},
        {
            "reissue_status": "in_progress",
            "reissue_is_error": None,
            "reissue_receipt_matches": False,
        },
        {"reissue_is_error": True},
        {"reissue_receipt_matches": False},
        {"late_answer_matches": False},
        {"permits_minted": 2},
        {"receipt_permit_matches": False},
        {"new_records": 2},
        {"derived_records": 0},
        {"records_completed": False},
        {"forwarded_key_matches_record": False},
        {"control_executions": 0},
        {"control_success": False},
        {"control_record_distinct": False},
    ],
)
def test_a_gateway_that_does_not_hold_the_property_fails(changes):
    premise, failures = UnkeyedMcpReissue.judge(dataclasses.replace(_held(), **changes))
    assert premise == []
    assert failures


def test_a_second_dispatch_in_the_native_configuration_still_fails():
    """Native dedupe keeps effects at one; the fault layer still sees two."""
    premise, failures = UnkeyedMcpReissue.judge(
        dataclasses.replace(
            _held(), crossings=2, reached_tool=2, debits=2, sent_attempts=2
        )
    )
    assert premise == []
    assert any("dispatched the re-issue again" in failure for failure in failures)


def _refused(code: int, message: str, **changes) -> Observed:
    return dataclasses.replace(
        _held(),
        first_call="refused",
        first_refusal_code=code,
        first_refusal_message=message,
        executions_at_reissue=0,
        delayed_crossings=0,
        executions=0,
        crossings=0,
        **changes,
    )


@pytest.mark.parametrize(
    ("code", "message"),
    [
        (-32003, "idempotency_key_required"),
        (-32005, "idempotency_in_progress"),
        (-32003, "idempotency_key_reused"),
        (-32603, "internal_error"),
    ],
)
def test_a_refused_original_is_a_failure_not_a_harness_error(code, message):
    """A gateway that will not derive a key for a mutating tool is the finding."""
    premise, failures = UnkeyedMcpReissue.judge(_refused(code, message))
    assert premise == []
    assert failures and message in failures[0]


@pytest.mark.parametrize(
    ("code", "message"),
    [
        (-32003, "intent_binding_mismatch"),
        (-32003, "wallet_scoped_key_required"),
        (-32003, "idempotency_key_required_for_human_approval"),
        (-32602, "invalid params"),
    ],
)
def test_a_refusal_from_the_labs_posture_is_an_error(code, message):
    """The lab's setup decided it, not the derived key: the run does not count."""
    premise, failures = UnkeyedMcpReissue.judge(_refused(code, message))
    assert premise and message in premise[0]
    assert failures == []


def test_a_refusal_caused_by_a_key_the_harness_sent_is_an_error():
    """The harness checks run before a refusal is blamed on the gateway."""
    premise, failures = UnkeyedMcpReissue.judge(
        _refused(-32003, "idempotency_key_required", keyed_calls=1)
    )
    assert premise and "carried a key" in premise[0]
    assert failures == []


def test_an_original_with_no_completion_time_fails_rather_than_reads_as_completed():
    premise, failures = UnkeyedMcpReissue.judge(
        dataclasses.replace(_held(), reissue_lead_ms=None)
    )
    assert premise == []
    assert any("no completion time" in failure for failure in failures)


def test_a_missing_late_answer_does_not_decide_the_verdict():
    assert UnkeyedMcpReissue.judge(
        dataclasses.replace(_held(), late_answer_seen=False, late_answer_matches=None)
    ) == ([], [])


# -- harness plumbing ------------------------------------------------------------


def test_the_mcp_client_session_accepts_event_hooks_without_changing_its_callers():
    parameter = inspect.signature(GatewayUnderTest.mcp_client_session).parameters[
        "event_hooks"
    ]
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert parameter.default is None


def test_the_defaults_are_part_of_the_definition_hash():
    """Class attributes are hashed with the class source; module constants are not."""
    source = inspect.getsource(UnkeyedMcpReissue)
    for name in (
        "delay_ms",
        "abandon_after_seconds",
        "reissue_timeout_seconds",
        "gate_seconds",
        "drain_seconds",
        "control_timeout_seconds",
    ):
        assert name in vars(UnkeyedMcpReissue), name
        assert re.search(rf"^    {name} = ", source, re.MULTILINE), name
