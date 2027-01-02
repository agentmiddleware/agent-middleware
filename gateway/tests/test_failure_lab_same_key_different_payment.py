"""T23's verdict rules, draft comparison and wire tap, without a gateway.

The end-to-end run is the fast tier's (``python -m failure_lab run --tier
fast`` in CI); these tests pin the rules that decide its verdict, so a broken
harness reads as ERROR, a gateway that lets a reused key through to another
payment reads as FAIL, and the HTTP status of a refusal is recorded against
IETF draft-ietf-httpapi-idempotency-key-header-09 without deciding the
verdict. Inputs are statuses, counts, reasons and client-chosen values only:
the judge never handles a product record.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import inspect
import json
import re
from types import SimpleNamespace

import httpx
import pytest

from failure_lab.configurations import Configuration
from failure_lab.gateway import GATEWAY_TOOL_ID
from failure_lab.scenarios.base import Verdict
from failure_lab.scenarios.t23_same_key_different_payment import (
    SameKeyDifferentPayment,
)

T23 = SameKeyDifferentPayment
Answer = T23.Answer
Observed = T23.Observed

_KEY = "idem:refund:pay_t23"
_API_KEY_VALUE = "test-supplied-api-key-value-0023"
_ENVELOPE = {
    "code": "idempotency_key_reused",
    "message": "This request key was already used with different arguments.",
    "fix": "Use a new request key for a new action.",
}


def _answer(surface: str, **changes) -> Answer:
    """A refused mismatch on ``surface`` with the shape the repository documents."""
    shapes = {
        T23.rest_surface: {
            "key_header": True,
            "body_key": True,
            "permit_reference": None,
            "http_status": 409,
            "jsonrpc_code": None,
            "x_request_id": True,
        },
        T23.messages_surface: {
            "key_header": False,
            "body_key": True,
            "permit_reference": None,
            "http_status": 200,
            "jsonrpc_code": -32603,
            "x_request_id": False,
        },
        T23.standard_surface: {
            "key_header": True,
            "body_key": None,
            "permit_reference": True,
            "http_status": 200,
            "jsonrpc_code": -32603,
            "x_request_id": False,
        },
        T23.direct_surface: {
            "key_header": True,
            "body_key": False,
            "permit_reference": None,
            "http_status": 409,
            "jsonrpc_code": None,
            "x_request_id": False,
        },
    }
    native = surface == T23.direct_surface
    fields = {
        "surface": surface,
        "key_matches": True,
        "reason": T23.native_reason if native else T23.gateway_reason,
        "data_code": None if native else T23.gateway_reason,
        "content_type": None if native else "application/json",
        "envelope": {} if native else dict(_ENVELOPE),
        "kind": "refused",
        "result_is_error": None,
        "dispatch_delta": 1 if native else 0,
        "debit_delta": None if native else 0,
        "receipt_delta": None if native else 0,
        "record_delta": None if native else 0,
        "attempt_delta": None if native else 0,
        "permit_delta": None if native else 0,
        **shapes[surface],
    }
    fields.update(changes)
    return Answer(**fields)


def _gateway_answers(**changes_by_surface) -> tuple[Answer, ...]:
    return tuple(
        _answer(surface, **changes_by_surface.get(surface, {}))
        for surface in (T23.rest_surface, T23.messages_surface, T23.standard_surface)
    )


def _held(configuration: str = Configuration.GATEWAY_NAIVE.value) -> Observed:
    """An observation in which every premise and every guarantee held."""
    uses_gateway = configuration in (
        Configuration.GATEWAY_NATIVE.value,
        Configuration.GATEWAY_NAIVE.value,
    )
    return Observed(
        configuration=configuration,
        uses_gateway=uses_gateway,
        changed_fields=("payment_id",),
        operation_id_held=True,
        native_idempotency=configuration
        in (Configuration.DIRECT_NATIVE.value, Configuration.GATEWAY_NATIVE.value),
        native_scope="operation_id",
        settle_status="success" if uses_gateway else "succeeded",
        settle_receipt_outcome="success" if uses_gateway else None,
        executions_after_settle=1,
        probe_payment_effects_before=0,
        dispatches_after_settle=1 if uses_gateway else None,
        answers=_gateway_answers() if uses_gateway else (_answer(T23.direct_surface),),
        tool_listed=True if uses_gateway else None,
        executions=1,
        probe_payment_effects=0,
        dispatch_delta=0 if uses_gateway else None,
        debit_delta=0 if uses_gateway else None,
        net_debit_delta=0 if uses_gateway else None,
        receipt_delta=0 if uses_gateway else None,
        record_delta=0 if uses_gateway else None,
        attempt_delta=0 if uses_gateway else None,
        permit_delta=0 if uses_gateway else None,
        control_status="success" if uses_gateway else "succeeded",
        control_executions=1,
    )


# -- the held observation ------------------------------------------------------


@pytest.mark.parametrize(
    "configuration",
    [
        Configuration.DIRECT_NATIVE.value,
        Configuration.GATEWAY_NATIVE.value,
        Configuration.GATEWAY_NAIVE.value,
    ],
)
def test_the_held_observation_passes(configuration):
    assert T23.judge(_held(configuration)) == ([], [])


def test_the_naive_baseline_is_observed_not_judged():
    """A executes the other payment's refund; the judge records it, not fails it."""
    naive = dataclasses.replace(
        _held(Configuration.DIRECT_NAIVE.value),
        answers=(
            _answer(
                T23.direct_surface,
                kind="result",
                http_status=201,
                reason=None,
                result_is_error=False,
            ),
        ),
        executions=2,
        probe_payment_effects=1,
    )
    assert T23.judge(naive) == ([], [])


def test_the_expected_map_and_tier():
    assert T23.expected == {
        "A_direct_naive": "OBSERVED",
        "B_direct_native_idempotency": "PASS",
        "C_gateway_with_native_idempotency": "PASS",
        "D_gateway_naive_downstream": "PASS",
    }
    assert T23.tier == "fast"


# -- premises: a run that did not measure the scenario is an ERROR -------------


def _replace_answer(observed: Observed, surface: str, **changes) -> Observed:
    return dataclasses.replace(
        observed,
        answers=tuple(
            dataclasses.replace(a, **changes) if a.surface == surface else a
            for a in observed.answers
        ),
    )


@pytest.mark.parametrize(
    ("mutate", "phrase"),
    [
        (
            lambda o: dataclasses.replace(o, changed_fields=("payment_id", "amount")),
            "want only payment_id",
        ),
        (
            lambda o: dataclasses.replace(o, operation_id_held=False),
            "want only payment_id",
        ),
        (
            lambda o: dataclasses.replace(o, settle_status="timeout"),
            "the settle did not settle",
        ),
        (
            lambda o: dataclasses.replace(o, settle_receipt_outcome="failure"),
            "the settle did not settle",
        ),
        (
            lambda o: dataclasses.replace(o, executions_after_settle=0),
            "the settle did not settle",
        ),
        (
            lambda o: dataclasses.replace(o, dispatches_after_settle=2),
            "the settle did not settle",
        ),
        (
            lambda o: dataclasses.replace(o, probe_payment_effects_before=1),
            "the settle did not settle",
        ),
        (
            lambda o: _replace_answer(o, T23.rest_surface, key_matches=False),
            "did not carry the settle's key",
        ),
        (
            lambda o: _replace_answer(o, T23.rest_surface, key_header=False),
            "in both the header and the body",
        ),
        (
            lambda o: _replace_answer(o, T23.messages_surface, body_key=False),
            "did not carry the key in mcpContext",
        ),
        (
            lambda o: _replace_answer(o, T23.standard_surface, permit_reference=False),
            "the settle's permit",
        ),
        (
            lambda o: _replace_answer(o, T23.standard_surface, key_header=False),
            "the settle's permit",
        ),
        (
            lambda o: _replace_answer(o, T23.standard_surface, permit_delta=1),
            "minted a new permit",
        ),
        (
            lambda o: dataclasses.replace(o, tool_listed=False),
            "was not listed",
        ),
        (
            lambda o: dataclasses.replace(o, control_executions=0),
            "fresh-key control did not execute once",
        ),
        (
            lambda o: _replace_answer(
                o, T23.rest_surface, http_status=401, reason="unauthorized"
            ),
            "for a reason this scenario does not measure",
        ),
    ],
)
def test_a_run_that_did_not_measure_the_scenario_is_an_error(mutate, phrase):
    premise, failures = T23.judge(mutate(_held()))
    assert failures == []
    assert any(phrase in line for line in premise), premise


def test_a_native_baseline_not_keyed_on_the_operation_is_an_error():
    observed = dataclasses.replace(
        _held(Configuration.DIRECT_NATIVE.value), native_scope="idempotency_key"
    )
    premise, failures = T23.judge(observed)
    assert failures == []
    assert any("not keyed on the operation id" in line for line in premise)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda o: _replace_answer(
            o, T23.rest_surface, http_status=403, reason="permit_revoked"
        ),
        lambda o: _replace_answer(o, T23.standard_surface, permit_delta=1),
    ],
)
def test_an_unmeasured_answer_with_no_effect_is_an_error(mutate):
    premise, failures = T23.judge(mutate(_held()))
    assert premise and failures == []


@pytest.mark.parametrize(
    "mutate",
    [
        lambda o: _replace_answer(
            dataclasses.replace(o, executions=2, probe_payment_effects=1),
            T23.rest_surface,
            http_status=403,
            reason="permit_revoked",
        ),
        lambda o: _replace_answer(
            dataclasses.replace(o, dispatch_delta=1, debit_delta=1),
            T23.standard_surface,
            permit_delta=1,
        ),
    ],
)
def test_an_unmeasured_answer_does_not_hide_an_effect(mutate):
    """Only the gateway or the downstream can cause the effect, so it reads FAIL."""
    premise, failures = T23.judge(mutate(_held()))
    assert premise == []
    assert any("want 1" in line or "want 0" in line for line in failures), failures
    assert any(
        "does not measure" in line or "minted a new permit" in line for line in failures
    ), failures


def test_an_unmeasured_answer_does_not_hide_another_answers_failure():
    """A 5xx on one route is the gateway's failure whatever another route said."""
    observed = _replace_answer(
        _replace_answer(_held(), T23.rest_surface, http_status=500),
        T23.messages_surface,
        http_status=403,
        jsonrpc_code=None,
        reason="access_denied",
    )
    premise, failures = T23.judge(observed)
    assert premise == []
    assert any("failed instead of refusing" in line for line in failures), failures
    assert any("does not measure" in line for line in failures), failures


def test_a_premise_error_suppresses_the_failures_it_would_otherwise_cause():
    """A run that also leaked an execution still reads as ERROR, not FAIL."""
    observed = dataclasses.replace(_held(), tool_listed=False, executions=2)
    premise, failures = T23.judge(observed)
    assert premise and failures == []


# -- guarantees: a gateway that lets the mismatch through FAILS ---------------


@pytest.mark.parametrize(
    ("mutate", "phrase"),
    [
        (
            lambda o: _replace_answer(
                o, T23.rest_surface, kind="result", result_is_error=False
            ),
            "was not refused",
        ),
        (
            lambda o: _replace_answer(
                o, T23.messages_surface, kind="result", result_is_error=False
            ),
            "was not refused",
        ),
        (
            lambda o: _replace_answer(
                o, T23.rest_surface, reason=T23.in_progress_reason
            ),
            "answered in progress",
        ),
        (
            lambda o: _replace_answer(
                o,
                T23.messages_surface,
                jsonrpc_code=-32005,
                reason="request in progress",
            ),
            "answered in progress",
        ),
        (
            lambda o: _replace_answer(
                o, T23.standard_surface, reason="internal_error", data_code=None
            ),
            "failed instead of refusing as documented",
        ),
        (
            lambda o: _replace_answer(
                o, T23.rest_surface, http_status=500, reason="internal_error"
            ),
            "failed instead of refusing as documented",
        ),
        (
            lambda o: _replace_answer(
                o, T23.rest_surface, kind="broken", reason="ReadError"
            ),
            "failed instead of refusing as documented",
        ),
        (
            lambda o: _replace_answer(
                o, T23.standard_surface, kind="result", result_is_error=True
            ),
            "failed instead of refusing as documented",
        ),
        (
            lambda o: _replace_answer(o, T23.rest_surface, kind="timeout"),
            "gave no answer to a terminal conflict",
        ),
        (
            lambda o: _replace_answer(
                o, T23.rest_surface, reason="permit_args_mismatch"
            ),
            "refused under a reason other than idempotency_key_reused",
        ),
        (
            lambda o: _replace_answer(
                o, T23.rest_surface, http_status=422, reason="unprocessable"
            ),
            "refused under a reason other than idempotency_key_reused",
        ),
        (
            lambda o: dataclasses.replace(o, executions=2),
            "downstream executions for the operation (effect ledger) = 2",
        ),
        (
            lambda o: dataclasses.replace(o, probe_payment_effects=1),
            "against the other payment",
        ),
        (
            lambda o: dataclasses.replace(o, dispatch_delta=1),
            "moved dispatches 1",
        ),
        (
            lambda o: dataclasses.replace(o, debit_delta=1),
            "debits 1",
        ),
        (
            lambda o: dataclasses.replace(o, net_debit_delta=1),
            "net debits 1",
        ),
    ],
)
def test_a_gateway_that_does_not_hold_the_property_fails(mutate, phrase):
    premise, failures = T23.judge(mutate(_held()))
    assert premise == []
    assert any(phrase in line for line in failures), failures


def test_the_native_baseline_is_held_to_its_own_reason():
    observed = _replace_answer(
        _held(Configuration.DIRECT_NATIVE.value),
        T23.direct_surface,
        reason=T23.gateway_reason,
    )
    premise, failures = T23.judge(observed)
    assert premise == []
    assert any(T23.native_reason in line for line in failures), failures


def test_a_422_with_the_documented_reason_passes_and_is_recorded_differently():
    """The verdict rests on the instruments; the status only changes the record."""
    observed = _replace_answer(_held(), T23.rest_surface, http_status=422)
    assert T23.judge(observed) == ([], [])
    row = T23.compare_with_draft(
        observed.answers[0], configuration=observed.configuration
    )
    assert row["draft_09"]["matches_recommendation"] is True
    assert row["matches_repository_documentation"] is False


# -- classification -------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "kind"),
    [
        ({}, "documented"),
        ({"kind": "timeout", "reason": T23.gateway_reason}, "timeout"),
        ({"kind": "broken", "reason": T23.gateway_reason}, "internal"),
        ({"reason": T23.in_progress_reason}, "in_progress"),
        ({"jsonrpc_code": -32005, "reason": "busy"}, "in_progress"),
        ({"kind": "result", "result_is_error": False}, "not_refused"),
        ({"kind": "result", "result_is_error": True}, "internal"),
        ({"http_status": 502}, "internal"),
        ({"jsonrpc_code": -32603, "reason": "internal_error"}, "internal"),
        ({"http_status": 409, "reason": "other"}, "reason_miss"),
        ({"http_status": 422, "reason": "other"}, "reason_miss"),
        ({"http_status": 403, "reason": "denied"}, "other_refusal"),
    ],
)
def test_answers_are_classified_by_precedence(changes, kind):
    answer = _answer(T23.rest_surface, **changes)
    assert T23.classify(answer, documented_reason=T23.gateway_reason) == kind


def test_a_jsonrpc_refusal_with_the_documented_reason_is_not_an_internal_error():
    """-32603 carries both internal errors and this conflict; the reason decides."""
    answer = _answer(T23.messages_surface)
    assert answer.jsonrpc_code == -32603
    assert T23.classify(answer, documented_reason=T23.gateway_reason) == "documented"


# -- the draft-09 comparison ----------------------------------------------------


def test_a_409_on_rest_is_recorded_as_diverging_from_the_draft():
    row = T23.compare_with_draft(
        _answer(T23.rest_surface), configuration="D_gateway_naive_downstream"
    )
    assert row["http_status"] == 409
    assert row["matches_repository_documentation"] is True
    draft = row["draft_09"]
    assert draft["comparable"] is True
    assert draft["recommended_status"] == 422
    assert draft["matches_recommendation"] is False
    assert "exempts 409" in draft["reading"]
    assert row["envelope"]["fix"] == _ENVELOPE["fix"]


@pytest.mark.parametrize("surface", [T23.messages_surface, T23.standard_surface])
def test_a_jsonrpc_refusal_is_recorded_as_not_comparable(surface):
    row = T23.compare_with_draft(_answer(surface), configuration="C")
    assert row["matches_repository_documentation"] is True
    assert row["draft_09"]["comparable"] is False
    assert row["draft_09"]["matches_recommendation"] is None


def test_the_simulated_downstream_is_recorded_not_compared():
    row = T23.compare_with_draft(_answer(T23.direct_surface), configuration="B")
    assert row["draft_09"]["comparable"] is False
    assert row["repository_documents"] is None
    assert "matches_repository_documentation" not in row


def test_another_status_is_named_in_the_reading():
    row = T23.compare_with_draft(
        _answer(T23.rest_surface, http_status=400), configuration="C"
    )
    assert row["draft_09"]["matches_recommendation"] is False
    assert "names no use of 400" in row["draft_09"]["reading"]


def test_the_draft_reference_quotes_section_2_7():
    reference = T23.draft_reference
    assert reference["document"] == "draft-ietf-httpapi-idempotency-key-header-09"
    assert reference["section"] == "2.7"
    assert (reference["recommended_status"], reference["in_progress_status"]) == (
        422,
        409,
    )
    assert "SHOULD reply with an HTTP 422" in reference["reused_key_sentence"]
    assert "SHOULD reply with an HTTP 409" in reference["in_progress_sentence"]
    assert "with the exception of 409" in reference["correction_sentence"]


# -- remaining risks --------------------------------------------------------------


def test_the_risks_name_the_status_the_jsonrpc_shape_and_the_fix_text():
    sentences = T23.risk_sentences(_gateway_answers(), dispatch_delta=0, debit_delta=0)
    assert len(sentences) == 3
    rest, rpc, fix = sentences
    assert "HTTP 409 (idempotency_key_reused)" in rest
    assert "recommends 422" in rest and "uses 409 for a retry" in rest
    assert "refused on 3 of 3 routes with 0 additional dispatches" in rest
    assert "documentation (gateway/docs/concepts/request-keys.md)" in rest
    assert "body and documentation" not in rest
    assert rpc.startswith("On POST /mcp and POST /mcp/messages")
    assert "also used for internal errors" in rpc
    assert f'"{_ENVELOPE["fix"]}" A client' in fix


def test_the_risks_are_built_from_observed_values_so_they_deduplicate():
    """C and D observing the same answers produce the same sentences."""
    one = T23.risk_sentences(_gateway_answers(), dispatch_delta=0, debit_delta=0)
    two = T23.risk_sentences(_gateway_answers(), dispatch_delta=0, debit_delta=0)
    assert one == two


def test_a_422_on_rest_raises_no_status_risk():
    answers = _gateway_answers(**{T23.rest_surface: {"http_status": 422}})
    sentences = T23.risk_sentences(answers, dispatch_delta=0, debit_delta=0)
    assert not any(s.startswith(f"On {T23.rest_surface}") for s in sentences)


def test_a_jsonrpc_code_without_the_data_code_is_not_explained_as_the_conflict():
    answers = _gateway_answers(
        **{
            T23.messages_surface: {"data_code": None},
            T23.standard_surface: {"data_code": None},
        }
    )
    sentences = T23.risk_sentences(answers, dispatch_delta=0, debit_delta=0)
    assert not any("also used for internal errors" in s for s in sentences)


def test_an_answer_that_was_not_a_refusal_is_not_described_as_one():
    answers = _gateway_answers(
        **{T23.rest_surface: {"kind": "result", "http_status": 200, "reason": None}}
    )
    sentences = T23.risk_sentences(answers, dispatch_delta=1, debit_delta=1)
    assert not any(s.startswith(f"On {T23.rest_surface}") for s in sentences)
    in_progress = _gateway_answers(
        **{T23.rest_surface: {"reason": T23.in_progress_reason}}
    )
    sentences = T23.risk_sentences(in_progress, dispatch_delta=0, debit_delta=0)
    assert not any(s.startswith(f"On {T23.rest_surface}") for s in sentences)


def test_added_gateway_rows_are_named_only_when_there_are_some():
    none = T23.risk_sentences(
        _gateway_answers(),
        dispatch_delta=0,
        debit_delta=0,
        rows={"receipts": 0, "idempotency_records": 0, "attempts": 0, "permits": 0},
    )
    assert not any("added gateway rows" in s for s in none)
    some = T23.risk_sentences(
        _gateway_answers(),
        dispatch_delta=0,
        debit_delta=0,
        rows={"receipts": 1, "idempotency_records": 0, "attempts": 0, "permits": 0},
    )
    assert any("1 receipt(s)" in s and "denial-details.md" in s for s in some)


def _observation_text(observed: Observed, verdict: Verdict) -> str:
    premise, failures = T23.judge(observed)
    return T23._observation(
        observed, verdict=verdict, premise_errors=premise, failures=failures
    )


def test_the_naive_baseline_text_follows_the_counts():
    naive = _held(Configuration.DIRECT_NAIVE.value)
    two = dataclasses.replace(naive, executions=2, probe_payment_effects=1)
    assert "a different refund under the same operation id" in _observation_text(
        two, Verdict.OBSERVED
    )
    one = dataclasses.replace(naive, executions=1, probe_payment_effects=0)
    text = _observation_text(one, Verdict.OBSERVED)
    assert "a different refund" not in text
    assert "1 execution(s) under the operation, 0 of them" in text


def test_the_native_baseline_is_not_said_to_be_compared_with_the_draft():
    text = _observation_text(_held(Configuration.DIRECT_NATIVE.value), Verdict.PASS)
    assert "not compared with draft-09" in text
    assert "recorded against IETF" not in text


def test_the_gateway_pass_text_names_the_rows_it_compared():
    text = _observation_text(_held(), Verdict.PASS)
    assert (
        "0 receipt(s), 0 governed record(s), 0 dispatch attempt(s) and 0 permit(s)"
        in text
    )
    assert "that comparison does not decide this verdict" in text
    assert "recorded against IETF draft-09" in text


def test_an_unanswered_probe_is_not_said_to_have_answered():
    observed = _replace_answer(
        _held(), T23.rest_surface, kind="timeout", http_status=None
    )
    text = _observation_text(observed, Verdict.FAIL)
    assert f"{T23.rest_surface} gave no answer within 5 s" in text
    assert "answered HTTP None" not in text


def test_no_dash_characters_in_the_copy():
    sentences = T23.risk_sentences(_gateway_answers(), dispatch_delta=0, debit_delta=0)
    copy = [T23.title, T23.claim, *T23.limitations, *sentences]
    for text in copy:
        assert "\u2013" not in text and "\u2014" not in text, text


# -- the /mcp wire tap ------------------------------------------------------------


def _jsonrpc(method: str, *, meta: dict | None = None, key: str | None = _KEY):
    params = {"name": "refund", "arguments": {"payment_id": T23.probe_payment_id}}
    if meta is not None:
        params["_meta"] = meta
    headers = {"X-API-Key": _API_KEY_VALUE}
    if key is not None:
        headers["Idempotency-Key"] = key
    return httpx.Request(
        "POST",
        "http://gateway.test/mcp",
        json={"jsonrpc": "2.0", "id": 2, "method": method, "params": params},
        headers=headers,
    )


@pytest.mark.anyio
async def test_the_tap_reads_only_the_tool_call():
    tap = T23.Tap(key=_KEY, permit_meta_key=T23.permit_meta_key)
    await tap.on_request(_jsonrpc("initialize"))
    assert tap.request == {}
    await tap.on_request(_jsonrpc("tools/call", meta={T23.permit_meta_key: "p"}))
    assert tap.request == {
        "key_header": True,
        "key_matches": True,
        "permit_reference": True,
    }


@pytest.mark.anyio
async def test_the_tap_records_a_missing_or_different_key():
    tap = T23.Tap(key=_KEY, permit_meta_key=T23.permit_meta_key)
    await tap.on_request(_jsonrpc("tools/call", key=None))
    assert tap.request == {
        "key_header": False,
        "key_matches": False,
        "permit_reference": False,
    }
    await tap.on_request(_jsonrpc("tools/call", key="idem:other"))
    assert tap.request["key_header"] is True and tap.request["key_matches"] is False


@pytest.mark.anyio
async def test_the_tap_keeps_the_tool_call_answer_only():
    tap = T23.Tap(key=_KEY, permit_meta_key=T23.permit_meta_key)
    error = {
        "jsonrpc": "2.0",
        "id": 2,
        "error": {
            "code": -32603,
            "message": T23.gateway_reason,
            "data": dict(_ENVELOPE),
        },
    }
    other = httpx.Response(
        200,
        json={"jsonrpc": "2.0", "id": 1, "result": {}},
        request=_jsonrpc("tools/list"),
    )
    await tap.on_response(other)
    assert tap.response == {}
    answer = httpx.Response(
        200,
        json=error,
        headers={"x-request-id": "r"},
        request=_jsonrpc("tools/call"),
    )
    await tap.on_response(answer)
    assert tap.response["http_status"] == 200
    assert tap.response["x_request_id"] is True
    assert tap.response["body"] == error


@pytest.mark.anyio
async def test_the_tap_never_keeps_a_key_or_credential():
    tap = T23.Tap(key=_KEY, permit_meta_key=T23.permit_meta_key)
    await tap.on_request(_jsonrpc("tools/call", meta={T23.permit_meta_key: "p"}))
    kept = json.dumps(tap.request)
    assert _KEY not in kept and _API_KEY_VALUE not in kept


def test_jsonrpc_fields_read_the_error_object_and_its_data_code():
    fields = T23._jsonrpc_fields(
        {
            "error": {
                "code": -32603,
                "message": T23.gateway_reason,
                "data": dict(_ENVELOPE),
            }
        },
    )
    assert fields == {
        "jsonrpc_code": -32603,
        "reason": T23.gateway_reason,
        "data_code": T23.gateway_reason,
        "envelope": dict(_ENVELOPE),
    }
    result = T23._jsonrpc_fields({"result": {"isError": True}})
    assert result == {"kind": "result", "result_is_error": True}


def test_a_body_with_no_result_is_not_read_as_a_result():
    """A non-JSON-RPC error envelope stays a refusal and keeps its code."""
    envelope = {"detail": "Forbidden", "code": "forbidden", "message": "Forbidden"}
    fields = T23._jsonrpc_fields(envelope)
    assert "kind" not in fields
    assert fields["reason"] == "forbidden" and fields["data_code"] == "forbidden"
    assert T23._jsonrpc_fields({})["reason"] is None


def test_a_jsonrpc_answer_with_neither_field_is_broken():
    """A malformed JSON-RPC answer is a product failure, not an unmeasured refusal."""
    fields = T23._jsonrpc_fields({"jsonrpc": "2.0", "id": 1, "result": None})
    assert fields["kind"] == "broken"
    answer = _answer(T23.messages_surface, jsonrpc_code=None, data_code=None, **fields)
    assert T23.classify(answer, documented_reason=T23.gateway_reason) == "internal"


# -- the POST /mcp answer --------------------------------------------------------------


_SENT = {"key_header": True, "key_matches": True, "permit_reference": True}
_ERROR_BODY = {
    "jsonrpc": "2.0",
    "id": 2,
    "error": {"code": -32603, "message": T23.gateway_reason, "data": dict(_ENVELOPE)},
}


def _standard(response: dict, outcome: dict, request: dict = _SENT) -> Answer:
    seen = T23._standard_answer(
        {"surface": T23.standard_surface, "latency_ms": 1.0}, request, response, outcome
    )
    return T23._answer(seen, {"permits": 0})


def _wire(status: int, body: dict) -> dict:
    return {
        "http_status": status,
        "content_type": "application/json",
        "x_request_id": False,
        "body": body,
    }


def _verdict_with_standard(answer: Answer) -> tuple[list[str], list[str]]:
    observed = _held()
    return T23.judge(
        dataclasses.replace(
            observed,
            answers=tuple(
                answer if a.surface == T23.standard_surface else a
                for a in observed.answers
            ),
        )
    )


def test_the_documented_jsonrpc_refusal_is_read_from_the_wire():
    answer = _standard(
        _wire(200, _ERROR_BODY),
        {"kind": "mcp_error", "code": -32603, "message": T23.gateway_reason},
    )
    assert (answer.kind, answer.jsonrpc_code, answer.reason) == (
        "refused",
        -32603,
        T23.gateway_reason,
    )
    assert _verdict_with_standard(answer) == ([], [])


def test_a_documented_refusal_under_409_or_422_on_mcp_still_passes():
    """The SDK raises on a non-2xx answer; the answer, not the harness, is judged."""
    for status in (409, 422):
        answer = _standard(
            _wire(status, _ERROR_BODY), {"kind": "exception", "name": "ExceptionGroup"}
        )
        assert answer.http_status == status
        assert _verdict_with_standard(answer) == ([], [])


def test_a_5xx_on_mcp_is_the_gateways_failure_not_the_harness():
    answer = _standard(
        _wire(500, {"code": "internal_error", "message": "Internal Server Error"}),
        {"kind": "exception", "name": "ExceptionGroup"},
    )
    premise, failures = _verdict_with_standard(answer)
    assert premise == []
    assert failures and "failed instead of refusing" in failures[0]


def test_an_app_exception_after_the_call_was_sent_is_a_broken_answer():
    answer = _standard({}, {"kind": "exception", "name": "RuntimeError"})
    assert (answer.kind, answer.reason) == ("broken", "RuntimeError")
    premise, failures = _verdict_with_standard(answer)
    assert premise == []
    assert failures and "failed instead of refusing" in failures[0]


def test_an_mcp_error_with_no_answer_on_the_wire_keeps_its_own_fields():
    answer = _standard(
        {},
        {
            "kind": "mcp_error",
            "code": -32603,
            "message": T23.gateway_reason,
            "data": {"code": T23.gateway_reason},
        },
    )
    assert (answer.jsonrpc_code, answer.reason, answer.data_code) == (
        -32603,
        T23.gateway_reason,
        T23.gateway_reason,
    )


def test_an_mcp_read_timeout_is_a_timeout():
    answer = _standard({}, {"kind": "mcp_error", "code": 408, "message": "timed out"})
    assert answer.kind == "timeout"
    premise, failures = _verdict_with_standard(answer)
    assert premise == [] and "gave no answer" in failures[0]


def test_the_reader_treats_an_empty_request_as_the_harnesss():
    """The pure reader: no tools/call on the wire means no key travelled.

    ``_standard`` raises such a failure before reading it (see
    test_the_mcp_probe_raises_a_failure_before_the_call_went_out); this pins
    that the reader alone would still not charge it to the gateway.
    """
    answer = _standard({}, {"kind": "exception", "name": "ExceptionGroup"}, request={})
    premise, failures = _verdict_with_standard(answer)
    assert failures == []
    assert any("did not carry" in line for line in premise), premise


# -- the POST /mcp probe through a stub SDK session ------------------------------------------


class _Session:
    """Stands in for the reference SDK: runs the gateway client's event hooks,
    then fails the way the SDK does on the answer it was given."""

    def __init__(self, hooks: dict, key: str, status: int, body: dict, ending: str):
        self.hooks, self.key = hooks, key
        self.status, self.body, self.ending = status, body, ending

    async def initialize(self) -> None:
        if self.ending == "initialize_fails":
            raise ExceptionGroup("unhandled errors in a TaskGroup", [OSError("boom")])

    async def list_tools(self) -> SimpleNamespace:
        return SimpleNamespace(tools=[SimpleNamespace(name=GATEWAY_TOOL_ID)])

    async def call_tool(self, name, arguments, read_timeout_seconds, meta):
        from mcp.shared.exceptions import McpError
        from mcp.types import ErrorData

        request = httpx.Request(
            "POST",
            "http://gateway.test/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments, "_meta": meta},
            },
            headers={"Idempotency-Key": self.key},
        )
        for hook in self.hooks["request"]:
            await hook(request)
        response = httpx.Response(self.status, json=self.body, request=request)
        for hook in self.hooks["response"]:
            await hook(response)
        if self.ending == "result":
            return SimpleNamespace(isError=False)
        if self.ending == "mcp_error":
            error = self.body["error"]
            raise McpError(
                ErrorData(
                    code=error["code"], message=error["message"], data=error["data"]
                )
            )
        raise ExceptionGroup(
            "unhandled errors in a TaskGroup",
            [httpx.HTTPStatusError("status", request=request, response=response)],
        )


def _stub_gateway(status: int, body: dict, ending: str) -> SimpleNamespace:
    @contextlib.asynccontextmanager
    async def mcp_client_session(tenant, *, idempotency_key, event_hooks):
        yield _Session(event_hooks, idempotency_key, status, body, ending)

    return SimpleNamespace(
        standard_endpoint_enabled=contextlib.nullcontext,
        mcp_client_session=mcp_client_session,
    )


async def _probe(status: int, body: dict, ending: str) -> tuple[Answer, bool | None]:
    seen, listed = await T23()._standard(
        _stub_gateway(status, body, ending),
        SimpleNamespace(),
        key=_KEY,
        permit_id="client-chosen",
        arguments={"payment_id": T23.probe_payment_id},
    )
    return T23._answer(seen, {"permits": 0}), listed


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "ending"), [(200, "mcp_error"), (409, "exception"), (422, "exception")]
)
async def test_the_mcp_probe_judges_a_documented_refusal_however_it_arrives(
    status, ending
):
    answer, listed = await _probe(status, _ERROR_BODY, ending)
    assert listed is True
    assert (answer.http_status, answer.reason) == (status, T23.gateway_reason)
    assert (answer.key_header, answer.key_matches, answer.permit_reference) == (
        True,
        True,
        True,
    )
    assert _verdict_with_standard(answer) == ([], [])


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "body", "ending", "phrase"),
    [
        (
            500,
            {"code": "internal_error", "message": "Internal Server Error"},
            "exception",
            "failed instead of refusing",
        ),
        (200, {"jsonrpc": "2.0", "id": 2, "result": {}}, "result", "was not refused"),
    ],
)
async def test_the_mcp_probe_reads_a_gateway_failure_as_fail(
    status, body, ending, phrase
):
    answer, _ = await _probe(status, body, ending)
    premise, failures = _verdict_with_standard(answer)
    assert premise == []
    assert failures and phrase in failures[0]


@pytest.mark.anyio
async def test_the_mcp_probe_raises_a_failure_before_the_call_went_out():
    """Setup is the harness's: base.py records it as ERROR with its traceback."""
    with pytest.raises(ExceptionGroup):
        await _probe(200, _ERROR_BODY, "initialize_fails")


# -- the REST probe without an answer -------------------------------------------------------


class _Client:
    def __init__(self, behaviour: str) -> None:
        self.behaviour = behaviour

    async def post(self, url: str, json: dict, headers: dict) -> httpx.Response:
        if self.behaviour == "hang":
            await asyncio.sleep(5)
        raise httpx.ConnectError("refused by the test")


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("behaviour", "phrase"),
    [
        ("hang", "gave no answer to a terminal conflict"),
        ("raise", "failed instead of refusing as documented"),
    ],
)
async def test_a_rest_probe_with_no_answer_is_judged_on_the_answer(behaviour, phrase):
    """A timeout or a broken connection keeps the key it sent, so it reads FAIL."""
    scenario = T23()
    scenario.client_timeout_seconds = 0.05
    seen, response = await scenario._rest(
        SimpleNamespace(client=_Client(behaviour)),
        SimpleNamespace(wallet_id=None, headers={"X-API-Key": _API_KEY_VALUE}),
        permit_id="client-chosen",
        key=_KEY,
        arguments={"payment_id": T23.probe_payment_id},
    )
    assert response is None
    assert (seen["key_header"], seen["body_key"], seen["key_matches"]) == (
        True,
        True,
        True,
    )
    answer = T23._answer(seen, {"dispatches": 0, "debits": 0, "permits": 0})
    observed = _replace_answer(_held(), T23.rest_surface)
    observed = dataclasses.replace(
        observed,
        answers=(
            answer,
            *(a for a in observed.answers if a.surface != T23.rest_surface),
        ),
    )
    premise, failures = T23.judge(observed)
    assert premise == []
    assert any(phrase in line for line in failures), failures


# -- definition --------------------------------------------------------------------


def test_the_inputs_are_part_of_the_definition_hash():
    """Class attributes are hashed with the class source; module constants are not."""
    source = inspect.getsource(T23)
    for name in (
        "settled_payment_id",
        "probe_payment_id",
        "refund_amount",
        "client_timeout_seconds",
        "gateway_reason",
        "native_reason",
        "documented_answers",
        "draft_reference",
    ):
        assert name in vars(T23), name
        assert re.search(rf"^    {name} = ", source, re.MULTILINE), name


def test_the_title_parses_for_the_e2b_runner():
    assert "'" not in T23.title and '"' not in T23.title


def test_the_payments_differ_and_the_amount_is_held():
    assert T23.settled_payment_id != T23.probe_payment_id
    assert isinstance(T23.refund_amount, int) and T23.refund_amount > 0
