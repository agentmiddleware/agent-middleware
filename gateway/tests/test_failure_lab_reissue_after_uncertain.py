"""T22's wire recorder, preconditions and verdict rules, without a gateway.

The end-to-end run is the fast tier's (``python -m failure_lab run --tier
fast`` in CI); these tests pin the rules that decide its verdict, so a broken
harness reads as ERROR and a gateway that dispatches, charges, refunds or
answers the re-issue differently reads as FAIL. Inputs are counts, statuses,
comparisons and client-chosen values only: the judge never handles a product
record.
"""

from __future__ import annotations

import dataclasses
import inspect
import re

import httpx
import pytest

from failure_lab.scenarios.base import Verdict
from failure_lab.scenarios.t21_unkeyed_mcp_reissue import UnkeyedMcpReissue
from failure_lab.scenarios.t22_unkeyed_mcp_reissue_after_uncertain import (
    UnkeyedMcpReissueAfterUncertain,
)

T22 = UnkeyedMcpReissueAfterUncertain
Observed = T22.Observed

_API_KEY_VALUE = "test-supplied-api-key-value-0002"


def _wire() -> UnkeyedMcpReissueAfterUncertain.Wire:
    return T22.Wire(
        receipt_meta_key=T22.receipt_meta_key,
        idempotency_meta_key=T22.idempotency_meta_key,
        permit_meta_key=T22.permit_meta_key,
        no_resend_phrase=T22.no_resend_phrase,
    )


def _t21_wire() -> UnkeyedMcpReissue.Wire:
    return UnkeyedMcpReissue.Wire(
        receipt_meta_key=UnkeyedMcpReissue.receipt_meta_key,
        idempotency_meta_key=UnkeyedMcpReissue.idempotency_meta_key,
        permit_meta_key=UnkeyedMcpReissue.permit_meta_key,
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
            "arguments": {"operation_id": "refund:pay_t22", "amount": 5000},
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
        first_channel="result",
        first_status="delivery_uncertain",
        first_is_error=True,
        first_refusal_code=None,
        first_refusal_message=None,
        plan_applied=1,
        lost_crossings_at_answer=1,
        executions_at_answer=1,
        attempts_at_answer=1,
        attempt_state_at_answer="delivery_uncertain",
        attempt_completed_at_answer=True,
        receipt_outcomes_at_answer=("delivery_uncertain",),
        first_receipt_matches_gateway=True,
        first_dispatch_matches_attempt=True,
        records_at_answer=1,
        derived_record_completed_at_answer=True,
        debits_at_answer=1,
        refunds_at_answer=0,
        permits_at_answer=1,
        receipt_permit_matches=True,
        answered_after_completion_ms=5.0,
        reissue_sent=True,
        reissue_channel="result",
        reissue_status="delivery_uncertain",
        reissue_is_error=True,
        reissue_receipt_matches=True,
        reissue_dispatch_matches=True,
        new_rows_from_reissue=0,
        original_rows_unchanged=True,
        balance_unchanged=True,
        permit_spend_unchanged=True,
        executions=1,
        crossings=1,
        reached_tool=1,
        forwarded_key_matches_record=True,
        control_executions=1,
        control_crossings=1,
        control_success=True,
        control_receipt_distinct=True,
        control_record_distinct=True,
    )


def _refused(code: int, message: str, status: str, **changes) -> Observed:
    """The original refused before dispatch: nothing ran, nothing was armed."""
    fields = {
        "first_channel": "jsonrpc_error",
        "first_status": status,
        "first_is_error": None,
        "first_refusal_code": code,
        "first_refusal_message": message,
        "plan_applied": 0,
        "lost_crossings_at_answer": 0,
        "executions_at_answer": 0,
        **changes,
    }
    return dataclasses.replace(_held(), **fields)


# -- the wire recorder ---------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"headers": {"Idempotency-Key": "client-chosen-key-2"}},
        {
            "params": {
                "_meta": {"io.agentmiddleware/idempotency_key": "client-chosen-key-2"}
            }
        },
        {"params": {"_meta": {"io.agentmiddleware/idempotency_key": None}}},
        {"params": {"mcpContext": {"idempotency_key": "client-chosen-key-2"}}},
        {"params": {"_meta": {"io.agentmiddleware/permit_id": "client-chosen"}}},
        {"headers": {"X-AMW-Intent": "client-chosen"}},
    ],
)
def test_t22_reads_requests_exactly_as_t21_does(change):
    """Two copies of one recorder must not drift on what counts as keyed."""
    request = _call(2, **change)
    assert _wire().describe_request(request, at_ms=0.0) == _t21_wire().describe_request(
        request, at_ms=0.0
    )


def test_an_uncertain_answer_is_read_with_its_instruction_and_attempt():
    request = _call(2)
    response = httpx.Response(
        200,
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "result": {
                "isError": True,
                "content": [
                    {"type": "text", "text": "Do not resend or retry this call."}
                ],
                "_meta": {"outcome": "delivery_uncertain"},
            },
        },
        request=request,
    )
    entry = _wire().describe_response(response, at_ms=1.0)
    assert entry["is_error"] is True
    assert entry["outcome"] == "delivery_uncertain"
    assert entry["says_no_resend"] is True
    assert entry["dispatch_attempt_id"] is None


def test_an_error_answer_is_read_as_t21_reads_it():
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
    ours = _wire().describe_response(response, at_ms=1.0)
    theirs = _t21_wire().describe_response(response, at_ms=1.0)
    assert {key: ours[key] for key in theirs} == theirs
    assert ours["says_no_resend"] is False


def test_the_recorder_never_keeps_a_key_or_credential():
    wire = _wire()
    wire.entries.append(
        wire.describe_request(
            _call(2, headers={"Idempotency-Key": "client-chosen-key-2"}), at_ms=0.0
        )
    )
    text = repr(wire.entries)
    assert _API_KEY_VALUE not in text
    assert "client-chosen-key-2" not in text


# -- preconditions ---------------------------------------------------------------


def _preconditions(**changes) -> list[str]:
    values = {
        "window_seconds": 120,
        "minimum_window_seconds": T22.minimum_window_seconds,
        "tool_registered": True,
        "tool_read_only": False,
        "hold_seconds": T22.hold_seconds,
        "call_timeout_seconds": 2.0,
        "first_call_timeout_seconds": T22.first_call_timeout_seconds,
        "finalize_margin_seconds": T22.finalize_margin_seconds,
        "reissue_timeout_seconds": T22.reissue_timeout_seconds,
        "in_progress_wait_seconds": 40.0,
        "lock_wait_seconds": T22.unkeyed_lock_wait_seconds,
    }
    values.update(changes)
    return T22.preconditions(**values)


def test_the_defaults_satisfy_the_preconditions_with_the_lab_timeouts():
    assert _preconditions() == []


@pytest.mark.parametrize(
    "changes",
    [
        {"window_seconds": 0},
        {"window_seconds": 29},
        {"tool_registered": False},
        {"tool_read_only": True},
        {"first_call_timeout_seconds": 5.0},
        {"hold_seconds": 8.0},
        {"reissue_timeout_seconds": 45.0},
    ],
)
def test_a_configuration_that_cannot_be_the_scenario_is_refused_before_any_request(
    changes,
):
    assert _preconditions(**changes)


# -- the verdict -----------------------------------------------------------------


def test_the_held_observation_passes():
    assert T22.judge(_held()) == ([], [])


@pytest.mark.parametrize(
    "changes",
    [
        {"tool_listed": False},
        {"keyed_calls": 1},
        {"call_ids": (2,)},
        {"call_ids": (2, 2)},
        {"call_ids": (2, None)},
        {"plan_applied": 0},
        {"lost_crossings_at_answer": 0},
        {"lost_crossings_at_answer": 2},
        {"executions_at_answer": 0},
    ],
)
def test_a_run_that_did_not_measure_the_scenario_is_an_error(changes):
    """A broken harness must not match the expected PASS, nor read as FAIL."""
    premise, failures = T22.judge(dataclasses.replace(_held(), **changes))
    assert premise
    assert failures == []


def test_an_original_that_succeeded_because_no_fault_fired_is_an_error():
    premise, failures = T22.judge(
        dataclasses.replace(
            _held(),
            first_status="success",
            first_is_error=False,
            plan_applied=0,
            lost_crossings_at_answer=0,
        )
    )
    assert premise and "fault did not fire" in premise[0]
    assert failures == []


@pytest.mark.parametrize(
    "changes",
    [
        {"first_status": "success", "first_is_error": False},
        {"first_channel": "jsonrpc_error", "first_is_error": None},
        {"first_status": "failed_refunded"},
        {"attempt_completed_at_answer": False},
        {"attempt_state_at_answer": "dispatch_claimed"},
        {"receipt_outcomes_at_answer": ("delivery_uncertain", "success")},
        {"first_receipt_matches_gateway": False},
        {"first_dispatch_matches_attempt": False},
        {"records_at_answer": 2},
        {"derived_record_completed_at_answer": False},
        {"refunds_at_answer": 1},
        {"debits_at_answer": 2},
        {"permits_at_answer": 2},
        {"answered_after_completion_ms": 0.0},
        {"answered_after_completion_ms": -1.0},
        {"reissue_channel": "jsonrpc_error", "reissue_is_error": None},
        {"reissue_channel": "timeout", "reissue_status": "timeout"},
        {"reissue_status": "in_progress", "reissue_is_error": None},
        {"reissue_status": "denied", "reissue_is_error": None},
        {"reissue_status": "success", "reissue_is_error": False},
        {"reissue_receipt_matches": False},
        {"reissue_dispatch_matches": False},
        {"new_rows_from_reissue": 1},
        {"original_rows_unchanged": False},
        {"balance_unchanged": False},
        {"permit_spend_unchanged": False},
        {"executions": 2},
        {"crossings": 2, "reached_tool": 2},
        {"forwarded_key_matches_record": False},
        {"control_executions": 0},
        {"control_success": False},
        {"control_record_distinct": False},
    ],
)
def test_a_gateway_that_does_not_hold_the_property_fails(changes):
    premise, failures = T22.judge(dataclasses.replace(_held(), **changes))
    assert premise == []
    assert failures


def test_a_first_answer_timeout_is_the_gateways_failure():
    """The client waited more than twice the gateway's own call timeout."""
    premise, failures = T22.judge(
        dataclasses.replace(
            _held(),
            first_channel="timeout",
            first_status="timeout",
            call_ids=(2,),
            reissue_sent=False,
        )
    )
    assert premise == []
    assert failures and "did not answer the original" in failures[0]


def test_a_roll_forward_to_a_new_slot_fails_rather_than_reads_as_an_error():
    premise, failures = T22.judge(
        dataclasses.replace(
            _held(),
            reissue_status="success",
            reissue_is_error=False,
            reissue_receipt_matches=False,
            reissue_dispatch_matches=False,
            new_rows_from_reissue=5,
            executions=2,
            crossings=2,
            reached_tool=2,
        )
    )
    assert premise == []
    assert len(failures) >= 3


@pytest.mark.parametrize(
    ("code", "message", "status"),
    [
        (-32003, "idempotency_key_required", "denied"),
        (-32005, "idempotency_in_progress", "in_progress"),
        (-32003, "idempotency_key_reused", "key_conflict"),
        (-32603, "internal_error", "internal_error"),
    ],
)
def test_a_refusal_by_the_derived_key_path_is_a_failure(code, message, status):
    premise, failures = T22.judge(_refused(code, message, status))
    assert premise == []
    assert failures and message in failures[0]


@pytest.mark.parametrize(
    ("code", "message", "status"),
    [
        (-32003, "key_tool_not_allowed", "denied"),
        (-32003, "wallet_human_approval_required", "denied"),
        (-32602, "invalid params", "invalid_params"),
    ],
)
def test_a_refusal_from_the_labs_posture_is_an_error(code, message, status):
    premise, failures = T22.judge(_refused(code, message, status))
    assert premise and message in premise[0]
    assert failures == []


def test_an_error_after_dispatch_is_the_gateways_failure_not_the_posture():
    """A receipt-less JSON-RPC error after the tool ran cannot be a posture refusal."""
    premise, failures = T22.judge(
        _refused(
            -32007,
            "receipt_write_contended_after_effects",
            "error",
            plan_applied=1,
            executions_at_answer=1,
        )
    )
    assert premise == []
    assert failures and "dispatched the original" in failures[0]
    assert "receipt_write_contended_after_effects" in failures[0]


def test_the_ordering_rule_reads_only_one_attempt():
    """Two attempts are reported as two attempts, not as an ordering problem."""
    premise, failures = T22.judge(
        dataclasses.replace(
            _held(), attempts_at_answer=2, answered_after_completion_ms=None
        )
    )
    assert premise == []
    assert any("attempts 2" in line for line in failures), failures
    assert not any(
        "before the gateway's recorded completion" in line for line in failures
    )


def test_a_reissue_uncertain_on_the_wrong_channel_names_the_channel():
    premise, failures = T22.judge(
        dataclasses.replace(
            _held(), reissue_channel="jsonrpc_error", reissue_is_error=None
        )
    )
    assert premise == []
    assert any(
        "re-issue's delivery_uncertain came back as a JSON-RPC" in line
        for line in failures
    )


def _observation(observed: Observed, failures: list[str]) -> str:
    return T22._observation(
        observed,
        verdict=Verdict.FAIL,
        premise_errors=[],
        failures=failures,
        ids=list(observed.call_ids),
        prefix="mcp-retry-",
        protocol_version="2025-11-25",
    )


def test_a_refused_original_is_not_reported_as_executed():
    observed = _refused(-32003, "idempotency_key_required", "denied", call_ids=(2,))
    text = _observation(observed, T22.judge(observed)[1])
    assert "the tool executed" not in text
    assert "JSON-RPC error -32003 idempotency_key_required" in text


def test_an_unanswered_original_is_not_reported_as_answered():
    observed = dataclasses.replace(
        _held(),
        first_channel="timeout",
        first_status="timeout",
        call_ids=(2,),
        reissue_sent=False,
    )
    text = _observation(observed, T22.judge(observed)[1])
    assert "the tool executed" not in text
    assert "got no answer within its wait" in text


def test_a_refusal_caused_by_a_key_the_harness_sent_is_an_error():
    premise, failures = T22.judge(
        _refused(-32003, "idempotency_key_reused", "key_conflict", keyed_calls=1)
    )
    assert premise and "carried a key" in premise[0]
    assert failures == []


# -- classification and definition -----------------------------------------------


@pytest.mark.parametrize(
    ("message", "code", "status"),
    [
        ("delivery_uncertain", -32005, "delivery_uncertain"),
        ("idempotency_in_progress", -32005, "in_progress"),
        ("idempotency_key_reused", -32003, "key_conflict"),
        ("internal_error", -32603, "internal_error"),
        ("anything", -32003, "denied"),
    ],
)
def test_answers_are_classified_by_name_before_code(message, code, status):
    assert T22._classify(message, code, None) == status


def test_an_unclassified_failure_is_not_counted_as_a_known_outcome():
    assert T22._client_state("internal_error") == "no_information"
    assert T22._client_state("delivery_uncertain") == "explicit_uncertain"
    assert T22._client_state("denied") == "confirmed_rejected"
    assert T22._client_state("error") == "no_information"
    assert T22._client_state("timeout") == "no_information"
    for receipted in ("failed_refunded", "response_rejected", "failed_unrefunded"):
        assert T22._client_state(receipted) == "confirmed_rejected", receipted


def test_the_defaults_are_part_of_the_definition_hash():
    """Class attributes are hashed with the class source; module constants are not."""
    source = inspect.getsource(T22)
    for name in (
        "hold_seconds",
        "first_call_timeout_seconds",
        "reissue_timeout_seconds",
        "control_timeout_seconds",
        "drain_seconds",
        "finalize_margin_seconds",
    ):
        assert name in vars(T22), name
        assert re.search(rf"^    {name} = ", source, re.MULTILINE), name


def test_the_title_parses_for_the_e2b_runner():
    assert "'" not in T22.title and '"' not in T22.title
