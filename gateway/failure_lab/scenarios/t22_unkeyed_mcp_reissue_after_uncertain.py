"""Test 22 -- Unkeyed MCP re-issue after an uncertain outcome."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from failure_lab.configurations import (
    GATEWAY_CONFIGURATIONS,
    AttemptOutcome,
    Configuration,
    Target,
)
from failure_lab.faults import FaultMode, FaultPlan
from failure_lab.gateway import CLIENT_TERMINAL_OUTCOMES, GATEWAY_TOOL_ID
from failure_lab.scenarios.base import (
    REFUSED_STATUSES,
    ConfigurationResult,
    EventLog,
    Scenario,
    Timing,
    Verdict,
)


class UnkeyedMcpReissueAfterUncertain(Scenario):
    """T22: an unkeyed call answered delivery_uncertain, then re-issued.

    T21's re-issue arrives while the original is still in flight. Here the
    gateway has already answered the original: the downstream executed it and
    its response never came back, so the gateway's own call timeout classified
    the outcome as delivery_uncertain, kept the charge, signed a receipt and
    told the model "Do not resend or retry this call, with the same or a new
    idempotency key" (app/routers/mcp_standard.py). A model that resends
    anyway, with no key, gives the gateway only the call itself to match on;
    the derived key (app/services/mcp_retry_key.py) leaves the JSON-RPC id
    out, so the re-issue lands on the original's slot.

    Procedure, per gateway configuration: the reference MCP SDK client opens
    one session to ``POST /mcp`` and sends the refund with no key, against a
    downstream that executes it and withholds the answer
    (``FaultMode.RESPONSE_LOST_AFTER_EXECUTION``). The client waits for the
    gateway's answer, then sends the same call again in the same session, so
    the SDK gives it a new JSON-RPC id. A control with different arguments
    follows, after the counters are taken.

    VERDICT RULES
    -------------
    PASS needs the original answered as an isError result with outcome
    delivery_uncertain and a delivery_uncertain receipt; one execution
    (effect ledger) and one crossing that reached the tool (fault layer);
    gateway-reported, one attempt recorded delivery_uncertain, one debit kept,
    no refund, one auto permit and one completed governed record under a
    derived key that the downstream also saw; the re-issue answered with the
    same uncertain outcome, the same receipt and the same dispatch attempt;
    no row created or changed by the re-issue; and the control executed once
    under its own derived key. A run where a key, permit or intent went out
    on the wire, the two JSON-RPC ids are not distinct, the fault did not
    fire as armed, or the original was refused for a reason from the lab's
    posture is ERROR. Anything only the gateway can cause once the
    preconditions hold, including a refusal by the derived-key path, an
    internal error, or a client timeout on either call, is FAIL.
    """

    test_id = "T22"
    title = "Unkeyed MCP re-issue after an uncertain outcome"
    claim = (
        "When a standard MCP client re-issues an unkeyed tools/call with a new "
        "JSON-RPC id after the gateway has answered it delivery_uncertain, "
        "inside the effective unkeyed retry window (120 seconds by default), "
        "the gateway does not dispatch or charge it again: the re-issue gets "
        "the same uncertain receipt, and the one charge stands without a refund."
    )
    tier = "fast"
    configurations = GATEWAY_CONFIGURATIONS
    inapplicable_reason = (
        "a direct integration has no MCP endpoint and no JSON-RPC id here, and "
        "its client always sends a key; T03's direct arms are the baseline for "
        "a lost response that is retried"
    )
    expected = {
        Configuration.DIRECT_NAIVE.value: Verdict.NOT_APPLICABLE.value,
        Configuration.DIRECT_NATIVE.value: Verdict.NOT_APPLICABLE.value,
        Configuration.GATEWAY_NATIVE.value: Verdict.PASS.value,
        Configuration.GATEWAY_NAIVE.value: Verdict.PASS.value,
    }
    limitations = (
        "The scenario scripts the re-issue against the gateway's own answer, "
        "which tells the model not to resend or retry the call with the same "
        "or a new idempotency key. The reference MCP SDK never re-issues a "
        "request on its own; this models a model or application that ignores "
        "that instruction.",
        "The re-issue arrives about two seconds after the original, inside the "
        "effective unkeyed retry window, the smaller of "
        "MCP_UNKEYED_RETRY_WINDOW_SECONDS (default 300) and "
        "STANDARD_MCP_PERMIT_TTL_SECONDS (default 120). An unkeyed re-issue "
        "after the window, or one sent with a new client key, is a new call "
        "that runs and bills again by design; only the answer's text guards "
        "those cases, and they are not measured.",
        "The client waits for the gateway's answer before re-issuing, so the "
        "stored result is complete when the re-issue arrives. A re-issue sent "
        "while the original is still in flight, which later settles as "
        "uncertain, takes the gateway's bounded wait instead and is not "
        "measured here.",
        "The lost response is produced by an in-process fault layer that "
        "withholds the executed call's answer, and the gateway's own 2 second "
        "call timeout classifies it. Under the in-process transport that "
        "timeout also cancels the withheld request, so a downstream that keeps "
        "holding after the gateway gives up, as over a real network, is not "
        "exercised.",
        "The gateway keeps the charge on an uncertain outcome by design; this "
        "test measures that and does not argue for it. A delivery_uncertain "
        "receipt is not evidence about the downstream effect; only the "
        "independent effect ledger speaks to that here.",
        "No operator sweep or upstream status lookup runs between the two "
        "calls, so the gateway's promise never to rewrite a signed "
        "delivery_uncertain receipt is only observed for the re-issue, not "
        "for a later reconciliation.",
        "One process, one event loop, the in-process ASGI transport and "
        "SQLite. The standard client's calls are not journaled, so the "
        "independent read back does not cover them.",
    )

    # Defaults, read through ``self.options``. Class attributes, so a change
    # to any of them changes this scenario's definition hash.
    hold_seconds = 30.0
    first_call_timeout_seconds = 8.0
    reissue_timeout_seconds = 50.0
    control_timeout_seconds = 30.0
    drain_seconds = 10.0
    minimum_window_seconds = 30
    finalize_margin_seconds = 2.0
    #: The gateway's per-identity lock wait for an unkeyed call
    #: (app/routers/mcp_standard.py), added to its bounded wait when sizing
    #: the client's patience for the re-issue.
    unkeyed_lock_wait_seconds = 5.0
    slow_reissue_ms = 5000.0
    #: What the reference SDK raises when its read timeout expires
    #: (``httpx.codes.REQUEST_TIMEOUT``).
    sdk_read_timeout_code = 408
    internal_error_code = -32603
    #: Refusals of the original that are this scenario's finding (FAIL), as in
    #: T21: the gateway declining to derive a key for an unkeyed mutating
    #: call, and the two answers only its derived-key machinery can give once
    #: the wire shows no key. Any other refusal comes from the lab's posture.
    refusals_under_test = (
        "idempotency_key_required",
        "idempotency_in_progress",
        "idempotency_key_reused",
    )
    #: Outcomes the gateway signs for a call it charged; an original answered
    #: with one of these went past admission.
    charged_outcomes = (
        "delivery_uncertain",
        "response_rejected",
        "failed_refunded",
        "failed_unrefunded",
        "success",
    )
    uncertain = "delivery_uncertain"
    receipt_meta_key = "io.agentmiddleware/receipt"
    idempotency_meta_key = "io.agentmiddleware/idempotency_key"
    permit_meta_key = "io.agentmiddleware/permit_id"
    no_resend_phrase = "Do not resend"
    endpoint = "POST /mcp"
    guarantee_scope = (
        "Within the effective unkeyed retry window, an unkeyed mutating "
        "tools/call on POST /mcp with the same wallet, API key, verified "
        "principal, tool and canonical arguments resolves to the original's "
        "derived key and auto permit, whatever its JSON-RPC id. A stored "
        "delivery_uncertain result is not a refunded pre-dispatch failure, so "
        "it does not roll forward to a new slot: the re-issue replays it "
        "(docs/failure-semantics.md, docs/concepts/request-keys.md)."
    )

    class Wire:
        """What crossed the wire between the client and ``POST /mcp``.

        T21's recorder, plus the dispatch attempt an answer names and whether
        its text tells the model not to resend. Records which key sources a
        request carried (presence only, never the key), its JSON-RPC id,
        method and operation id, and what came back. No
        credential and no key or header value is stored, with one exception:
        the MCP-Protocol-Version header, whose value is the negotiated protocol
        version.
        """

        def __init__(
            self,
            *,
            receipt_meta_key: str,
            idempotency_meta_key: str,
            permit_meta_key: str,
            no_resend_phrase: str,
        ) -> None:
            self.entries: list[dict[str, Any]] = []
            self._origin = time.monotonic()
            self._receipt_meta_key = receipt_meta_key
            self._idempotency_meta_key = idempotency_meta_key
            self._permit_meta_key = permit_meta_key
            self._no_resend_phrase = no_resend_phrase

        def hooks(self) -> dict[str, list[Any]]:
            return {"request": [self.on_request], "response": [self.on_response]}

        def _at_ms(self) -> float:
            return round((time.monotonic() - self._origin) * 1000, 1)

        @staticmethod
        def _json(content: bytes) -> dict[str, Any]:
            try:
                parsed = json.loads(content or b"{}")
            except ValueError:
                return {}
            return parsed if isinstance(parsed, dict) else {}

        async def on_request(self, request: httpx.Request) -> None:
            self.entries.append(self.describe_request(request, at_ms=self._at_ms()))

        async def on_response(self, response: httpx.Response) -> None:
            if response.request.method != "POST":
                return
            try:
                await response.aread()
            except httpx.StreamError:
                return
            self.entries.append(self.describe_response(response, at_ms=self._at_ms()))

        def describe_request(
            self, request: httpx.Request, *, at_ms: float
        ) -> dict[str, Any]:
            try:
                body = self._json(request.content)
            except httpx.RequestNotRead:
                body = {}
            params = body.get("params")
            params = params if isinstance(params, dict) else {}
            meta = params.get("_meta")
            meta = meta if isinstance(meta, dict) else {}
            context = params.get("mcpContext")
            arguments = params.get("arguments")
            arguments = arguments if isinstance(arguments, dict) else {}
            return {
                "direction": "request",
                "at_ms": at_ms,
                "http_method": request.method,
                "method": body.get("method"),
                "jsonrpc_id": body.get("id"),
                "operation_id": arguments.get("operation_id"),
                "key_header": "idempotency-key" in request.headers,
                "meta_key": meta.get(self._idempotency_meta_key) is not None,
                "mcp_context": context is not None,
                "permit_reference": self._permit_meta_key in meta
                or (isinstance(context, dict) and "permit_id" in context),
                "intent_header": "x-amw-intent" in request.headers,
                "protocol_version_header": request.headers.get("mcp-protocol-version"),
            }

        def describe_response(
            self, response: httpx.Response, *, at_ms: float
        ) -> dict[str, Any]:
            body = self._json(response.content)
            result = body.get("result")
            result = result if isinstance(result, dict) else {}
            meta = result.get("_meta")
            meta = meta if isinstance(meta, dict) else {}
            receipt = meta.get(self._receipt_meta_key) or result.get("receipt")
            error = body.get("error")
            error = error if isinstance(error, dict) else {}
            data = error.get("data")
            if not receipt and isinstance(data, dict):
                receipt = data.get("receipt")
            receipt = receipt if isinstance(receipt, dict) else {}
            dispatch = meta.get("dispatch")
            if not isinstance(dispatch, dict) and isinstance(data, dict):
                dispatch = data.get("dispatch")
            dispatch = dispatch if isinstance(dispatch, dict) else {}
            content = result.get("content")
            texts = [
                item.get("text", "")
                for item in (content if isinstance(content, list) else [])
                if isinstance(item, dict) and isinstance(item.get("text"), str)
            ]
            return {
                "direction": "response",
                "at_ms": at_ms,
                "jsonrpc_id": body.get("id"),
                "http_status": response.status_code,
                "is_error": result.get("isError"),
                "outcome": meta.get("outcome") or receipt.get("outcome"),
                "receipt_id": receipt.get("receipt_id"),
                "error_code": error.get("code"),
                "error_message": error.get("message"),
                "dispatch_attempt_id": dispatch.get("attempt_id"),
                "says_no_resend": any(self._no_resend_phrase in t for t in texts),
            }

        def calls_for(self, operation_id: str) -> list[dict[str, Any]]:
            return [
                entry
                for entry in self.entries
                if entry["direction"] == "request"
                and entry["method"] == "tools/call"
                and entry["operation_id"] == operation_id
            ]

        def answer_for(self, jsonrpc_id: Any) -> dict[str, Any] | None:
            if jsonrpc_id is None:
                return None
            for entry in self.entries:
                if (
                    entry["direction"] == "response"
                    and entry["jsonrpc_id"] == jsonrpc_id
                ):
                    return entry
            return None

        def keyed_calls(self) -> int:
            return sum(
                1
                for entry in self.entries
                if entry["direction"] == "request"
                and entry["method"] == "tools/call"
                and (
                    entry["key_header"]
                    or entry["meta_key"]
                    or entry["mcp_context"]
                    or entry["permit_reference"]
                    or entry["intent_header"]
                )
            )

    @dataclass(frozen=True)
    class Observed:
        """Counts, statuses and comparisons the verdict is computed from.

        Derived in :meth:`run_configuration` from the instruments and the
        product's own records, so the judge never handles a product record.
        """

        tool_listed: bool
        keyed_calls: int
        call_ids: tuple[Any, ...]
        #: ``result`` (a CallToolResult), ``jsonrpc_error`` or ``timeout``
        #: (the SDK read timeout fired).
        first_channel: str
        first_status: str
        first_is_error: bool | None
        first_refusal_code: int | None
        first_refusal_message: str | None
        plan_applied: int
        lost_crossings_at_answer: int
        executions_at_answer: int
        attempts_at_answer: int
        attempt_state_at_answer: str | None
        attempt_completed_at_answer: bool
        receipt_outcomes_at_answer: tuple[str, ...]
        first_receipt_matches_gateway: bool
        first_dispatch_matches_attempt: bool
        records_at_answer: int
        derived_record_completed_at_answer: bool
        debits_at_answer: int
        refunds_at_answer: int
        permits_at_answer: int
        receipt_permit_matches: bool
        #: The client's receipt of the original's answer minus the gateway's
        #: completion time of its one attempt; None without exactly one attempt.
        answered_after_completion_ms: float | None
        reissue_sent: bool
        reissue_channel: str | None
        reissue_status: str | None
        reissue_is_error: bool | None
        reissue_receipt_matches: bool
        reissue_dispatch_matches: bool
        new_rows_from_reissue: int
        original_rows_unchanged: bool
        balance_unchanged: bool
        permit_spend_unchanged: bool
        executions: int
        crossings: int
        reached_tool: int
        forwarded_key_matches_record: bool
        control_executions: int
        control_crossings: int
        control_success: bool
        control_receipt_distinct: bool
        control_record_distinct: bool

    # -- preconditions and judgement (pure) -----------------------------------

    @staticmethod
    def preconditions(
        *,
        window_seconds: float,
        minimum_window_seconds: float,
        tool_registered: bool,
        tool_read_only: bool,
        hold_seconds: float,
        call_timeout_seconds: float,
        first_call_timeout_seconds: float,
        finalize_margin_seconds: float,
        reissue_timeout_seconds: float,
        in_progress_wait_seconds: float,
        lock_wait_seconds: float,
    ) -> list[str]:
        """Why this configuration cannot be the scenario it claims; empty if it can."""
        problems: list[str] = []
        if window_seconds < minimum_window_seconds:
            problems.append(
                f"the effective unkeyed retry window is {window_seconds:g} s, "
                f"below the {minimum_window_seconds:g} s this run needs (0 "
                "disables the derived key)"
            )
        if not tool_registered:
            problems.append("the lab's refund tool is not registered with the gateway")
        elif tool_read_only:
            problems.append(
                "the lab's refund tool is registered read_only, and the gateway "
                "derives no key for a read_only tool"
            )
        if (
            first_call_timeout_seconds
            < 2 * call_timeout_seconds + finalize_margin_seconds
        ):
            problems.append(
                f"the client waits {first_call_timeout_seconds:g} s for the "
                "original, less than twice the gateway's call timeout "
                f"({call_timeout_seconds:g} s) plus {finalize_margin_seconds:g} s, "
                "so it could give up before the gateway classifies the loss"
            )
        if hold_seconds <= first_call_timeout_seconds:
            problems.append(
                f"the downstream withholds its answer for {hold_seconds:g} s, "
                f"not longer than the client's wait ({first_call_timeout_seconds:g} "
                "s), so the fault layer's own sever, not the gateway's call "
                "timeout, could classify the loss"
            )
        needed = in_progress_wait_seconds + lock_wait_seconds + finalize_margin_seconds
        if reissue_timeout_seconds < needed:
            problems.append(
                f"the client's patience for the re-issue ({reissue_timeout_seconds:g} "
                f"s) is less than the gateway's bounded wait and lock wait plus "
                f"{finalize_margin_seconds:g} s ({needed:g} s)"
            )
        return problems

    @staticmethod
    def judge(
        observed: UnkeyedMcpReissueAfterUncertain.Observed,
    ) -> tuple[list[str], list[str]]:
        """Return ``(premise_errors, verdict_failures)``.

        Premise errors mean the run did not measure the scenario (ERROR).
        Verdict failures mean the gateway did not hold the property (FAIL).
        """
        o = observed
        cls = UnkeyedMcpReissueAfterUncertain
        premise: list[str] = []
        # What the harness sent is checked first.
        if not o.tool_listed:
            premise.append("the refund tool was not listed to the client")
        if o.keyed_calls:
            premise.append(
                f"{o.keyed_calls} tools/call request(s) carried a key, a permit "
                "or an intent, so the derived-key path was not what ran"
            )
        if premise:
            return premise, []
        if o.first_channel == "timeout":
            return [], [
                "the gateway did not answer the original within the client's "
                "wait, although that wait is more than twice its own call timeout"
            ]
        if (
            o.first_channel == "jsonrpc_error"
            and o.first_status not in cls.charged_outcomes
        ):
            refusal = f"{o.first_refusal_code} {o.first_refusal_message}"
            if o.first_refusal_code == cls.internal_error_code:
                return [], [
                    "the gateway failed the original unkeyed tools/call with an "
                    f"internal error ({refusal})"
                ]
            if o.first_refusal_message in cls.refusals_under_test:
                return [], [
                    f"the gateway refused the original unkeyed tools/call ({refusal}) "
                    "although the preconditions for a derived key held"
                ]
            if o.plan_applied or o.executions_at_answer:
                return [], [
                    "the gateway dispatched the original (fault applied "
                    f"{o.plan_applied}, effect ledger {o.executions_at_answer}) and "
                    f"then answered a JSON-RPC error ({refusal}) that names no "
                    "outcome for it"
                ]
            return [
                f"the original was refused ({refusal}) for a reason this scenario "
                "does not measure, so the lab's posture, not the derived key, "
                "decided it"
            ], []
        if len(o.call_ids) != 2 or None in o.call_ids or len(set(o.call_ids)) != 2:
            premise.append(
                f"the wire shows JSON-RPC ids {list(o.call_ids)} for the operation, "
                "not two distinct ids"
            )
        if (
            o.plan_applied != 1
            or o.lost_crossings_at_answer != 1
            or o.executions_at_answer < 1
        ):
            premise.append(
                "the fault did not fire as armed: fault applied "
                f"{o.plan_applied}, withheld answers at the fault layer "
                f"{o.lost_crossings_at_answer}, effect ledger "
                f"{o.executions_at_answer} when the original was answered; want "
                "1, 1 and at least 1"
            )
        if premise:
            return premise, []

        failures: list[str] = []
        if o.first_channel == "jsonrpc_error":
            failures.append(
                f"the original's {o.first_status} came back as a JSON-RPC error, "
                "which reads as retryable, not as an isError tool result"
            )
        elif o.first_status == "success" and not o.first_is_error:
            failures.append(
                "the gateway answered the original with a success it cannot "
                "support: the tool's answer never reached it"
            )
        elif o.first_status != cls.uncertain or o.first_is_error is not True:
            failures.append(
                f"the original was answered {o.first_status}, not "
                "delivery_uncertain, although the tool executed and its answer "
                "never came back"
            )
        if not (
            o.attempts_at_answer == 1
            and o.attempt_state_at_answer == cls.uncertain
            and o.attempt_completed_at_answer
            and o.receipt_outcomes_at_answer == (cls.uncertain,)
            and o.first_receipt_matches_gateway
            and o.first_dispatch_matches_attempt
        ):
            failures.append(
                "the gateway did not record what it answered: attempts "
                f"{o.attempts_at_answer} in state {o.attempt_state_at_answer} "
                f"(completed {o.attempt_completed_at_answer}), receipts "
                f"{list(o.receipt_outcomes_at_answer)}; want one completed "
                "delivery_uncertain attempt and receipt, named by the answer"
            )
        if (
            o.attempts_at_answer == 1
            and o.answered_after_completion_ms is not None
            and o.answered_after_completion_ms <= 0
        ):
            failures.append(
                "the client received the original's answer before the gateway's "
                "recorded completion of its attempt "
                f"({o.answered_after_completion_ms} ms)"
            )
        if o.records_at_answer != 1 or not o.derived_record_completed_at_answer:
            failures.append(
                f"{o.records_at_answer} new governed record(s); want one, "
                "completed, under a derived mcp-retry- key"
            )
        if o.debits_at_answer != 1 or o.refunds_at_answer != 0:
            failures.append(
                f"gateway-reported debits {o.debits_at_answer} and refunds "
                f"{o.refunds_at_answer} for the original; want the one charge "
                "kept (1, 0)"
            )
        if o.permits_at_answer != 1 or not o.receipt_permit_matches:
            failures.append(
                f"{o.permits_at_answer} auto permit(s) for the original; want "
                "one, named by its receipt"
            )
        if o.reissue_sent:
            if o.reissue_channel == "timeout":
                failures.append(
                    "the gateway did not answer the re-issue within the client's "
                    "patience, which exceeds its own bounded wait"
                )
            elif o.reissue_status == "success":
                failures.append("the re-issue was told it succeeded")
            elif o.reissue_status == "in_progress":
                failures.append(
                    "the re-issue was answered idempotency_in_progress although "
                    "the stored result was complete"
                )
            elif (
                o.reissue_channel == "jsonrpc_error"
                and o.reissue_status in cls.charged_outcomes
            ):
                failures.append(
                    f"the re-issue's {o.reissue_status} came back as a JSON-RPC "
                    "error, which reads as retryable, not as an isError tool result"
                )
            elif o.reissue_status != cls.uncertain or o.reissue_is_error is not True:
                failures.append(
                    f"the re-issue got {o.reissue_status} instead of a replay of "
                    "the stored uncertain outcome"
                )
            elif not (o.reissue_receipt_matches and o.reissue_dispatch_matches):
                failures.append(
                    "the re-issue was told the outcome is uncertain under a "
                    "different receipt or dispatch attempt"
                )
            if not (
                o.new_rows_from_reissue == 0
                and o.original_rows_unchanged
                and o.balance_unchanged
                and o.permit_spend_unchanged
            ):
                failures.append(
                    f"the re-issue changed gateway state: {o.new_rows_from_reissue} "
                    "new attempt, receipt, record, permit, debit or refund row(s), "
                    "original rows unchanged "
                    f"{o.original_rows_unchanged}, balance unchanged "
                    f"{o.balance_unchanged}, permit spend unchanged "
                    f"{o.permit_spend_unchanged}"
                )
        if o.executions != 1 or o.crossings != 1 or o.reached_tool != 1:
            failures.append(
                f"downstream executions (effect ledger) {o.executions} and "
                f"requests into the tool (fault layer) {o.crossings}, reaching it "
                f"{o.reached_tool}; want 1, 1, 1"
            )
        if not o.forwarded_key_matches_record:
            failures.append(
                "the key the downstream saw is not the derived key of the "
                "original's governed record"
            )
        if not (
            o.control_executions == 1
            and o.control_crossings == 1
            and o.control_success
            and o.control_receipt_distinct
            and o.control_record_distinct
        ):
            failures.append(
                "the distinct-arguments control did not execute once under its "
                f"own derived key (executions {o.control_executions}, crossings "
                f"{o.control_crossings}, success {o.control_success}), so a "
                "replay cannot be told apart from every unkeyed call being "
                "answered from one stored result"
            )
        return [], failures

    @staticmethod
    def _classify(
        message: str | None, code: int | None, receipt: dict[str, Any] | None
    ) -> str:
        """Outcome name for an answer, by receipt, then message, then code."""
        if receipt and isinstance(receipt.get("outcome"), str):
            return str(receipt["outcome"])
        if message == "idempotency_in_progress":
            return "in_progress"
        if message == "idempotency_key_reused":
            return "key_conflict"
        if message in (
            "delivery_uncertain",
            "failed_refunded",
            "response_rejected",
            "failed_unrefunded",
        ):
            return message
        if code == -32005:
            return "in_progress"
        if code == -32003:
            return "denied"
        if code == -32004:
            return "insufficient_funds"
        if code == -32006:
            return "response_rejected"
        if code == -32602:
            return "invalid_params"
        if code == -32603:
            return "internal_error"
        return "error"

    @staticmethod
    def _client_state(status: str | None) -> str:
        if status == "delivery_uncertain":
            return "explicit_uncertain"
        if status == "success":
            return "confirmed_success"
        if status in REFUSED_STATUSES or status in CLIENT_TERMINAL_OUTCOMES:
            return "confirmed_rejected"
        return "no_information"

    @staticmethod
    def _epoch(value: str | None) -> float | None:
        """Epoch seconds for the gateway's naive-UTC ISO timestamps."""
        if not value:
            return None
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()

    # -- the run ----------------------------------------------------------------

    async def _call(
        self, session: Any, refund: dict[str, Any], timeout: float, mcp_error: type
    ) -> dict[str, Any]:
        """One call_tool, normalised: channel, status, receipt and dispatch."""
        timing = Timing.start()
        answer: dict[str, Any] = {
            "channel": "result",
            "is_error": None,
            "receipt": None,
            "dispatch_attempt_id": None,
            "says_no_resend": False,
            "code": None,
            "message": None,
        }
        try:
            result = await session.call_tool(
                GATEWAY_TOOL_ID, refund, read_timeout_seconds=timedelta(seconds=timeout)
            )
        except mcp_error as exc:
            data = exc.error.data if isinstance(exc.error.data, dict) else {}
            receipt = data.get("receipt")
            dispatch = data.get("dispatch")
            answer.update(
                channel="timeout"
                if exc.error.code == self.sdk_read_timeout_code
                else "jsonrpc_error",
                code=exc.error.code,
                message=exc.error.message,
                receipt=receipt if isinstance(receipt, dict) else None,
                dispatch_attempt_id=dispatch.get("attempt_id")
                if isinstance(dispatch, dict)
                else None,
            )
            answer["status"] = (
                "timeout"
                if answer["channel"] == "timeout"
                else self._classify(
                    exc.error.message, exc.error.code, answer["receipt"]
                )
            )
        else:
            meta = result.meta if isinstance(result.meta, dict) else {}
            receipt = meta.get(self.receipt_meta_key)
            dispatch = meta.get("dispatch")
            texts = [getattr(item, "text", "") for item in result.content or []]
            answer.update(
                is_error=bool(result.isError),
                receipt=receipt if isinstance(receipt, dict) else None,
                dispatch_attempt_id=dispatch.get("attempt_id")
                if isinstance(dispatch, dict)
                else None,
                says_no_resend=any(self.no_resend_phrase in text for text in texts),
            )
            answer["status"] = (
                meta.get("outcome")
                if isinstance(meta.get("outcome"), str)
                else self._classify(None, None, answer["receipt"])
            )
        answer["latency_ms"] = timing.elapsed_ms
        return answer

    async def run_configuration(
        self, target: Target, log: EventLog
    ) -> ConfigurationResult:
        # Imported here, not at module level: importing app modules before the
        # lab boots would cache the gateway's settings from the ambient
        # environment for the whole run.
        from importlib.metadata import version as package_version

        from mcp.shared.exceptions import McpError
        from mcp.types import LATEST_PROTOCOL_VERSION

        from app.routers import mcp as governed_mcp
        from app.routers.mcp_standard import _effective_unkeyed_retry_window
        from app.services.mcp_retry_key import DERIVED_KEY_PREFIX
        from app.services.service_registry import get_service_registry

        gateway, tenant, _ = target.require_gateway()
        configuration = target.configuration.value
        hold = float(self.options.get("hold_seconds", self.hold_seconds))
        first_timeout = float(
            self.options.get(
                "first_call_timeout_seconds", self.first_call_timeout_seconds
            )
        )
        reissue_timeout = float(
            self.options.get("reissue_timeout_seconds", self.reissue_timeout_seconds)
        )
        control_timeout = float(
            self.options.get("control_timeout_seconds", self.control_timeout_seconds)
        )
        drain_seconds = float(self.options.get("drain_seconds", self.drain_seconds))

        settings = governed_mcp.settings
        in_progress_wait = max(
            1.0,
            settings.MCP_UPSTREAM_CONNECT_TIMEOUT_SECONDS
            + settings.MCP_UPSTREAM_CALL_TIMEOUT_SECONDS
            + 5.0,
        )
        # The lab tenant is not the demo tenant and its wallet needs no human
        # approval for this call, so the defaults match what the gateway uses.
        window = _effective_unkeyed_retry_window()
        record = get_service_registry().get_local(GATEWAY_TOOL_ID)
        op, refund = self.refund("pay_t22")
        control_op, control_refund = self.refund("pay_t22_control")
        settings_view = {
            "unkeyed_retry_window_seconds": settings.MCP_UNKEYED_RETRY_WINDOW_SECONDS,
            "standard_mcp_permit_ttl_seconds": settings.STANDARD_MCP_PERMIT_TTL_SECONDS,
            "effective_unkeyed_retry_window_seconds": window,
            "gateway_in_progress_wait_seconds": in_progress_wait,
            "gateway_call_timeout_seconds": gateway.call_timeout_seconds,
            "hold_seconds": hold,
            "first_call_timeout_seconds": first_timeout,
            "reissue_timeout_seconds": reissue_timeout,
            "mcp_sdk_version": package_version("mcp"),
            "sdk_latest_protocol_version": LATEST_PROTOCOL_VERSION,
            "gateway_guarantee_scope": self.guarantee_scope,
        }
        problems = self.preconditions(
            window_seconds=window,
            minimum_window_seconds=self.minimum_window_seconds,
            tool_registered=record is not None,
            tool_read_only=bool(record.get("read_only"))
            if record is not None
            else False,
            hold_seconds=hold,
            call_timeout_seconds=gateway.call_timeout_seconds,
            first_call_timeout_seconds=first_timeout,
            finalize_margin_seconds=self.finalize_margin_seconds,
            reissue_timeout_seconds=reissue_timeout,
            in_progress_wait_seconds=in_progress_wait,
            lock_wait_seconds=self.unkeyed_lock_wait_seconds,
        )
        if problems:
            measurements = await self.measure(target, [], operation_ids=[op])
            return self.result(
                target,
                verdict=Verdict.ERROR,
                observation=(
                    "Not run, because this configuration cannot be the scenario "
                    "it claims: " + "; ".join(problems) + "."
                ),
                measurements=measurements,
                extra={**settings_view, "premise_errors": problems, "operation_id": op},
            )

        baseline = await gateway.snapshot(tenant)
        plan = target.injector.arm(
            FaultPlan(
                mode=FaultMode.RESPONSE_LOST_AFTER_EXECUTION,
                operation_id=op,
                remaining=1,
                hold_seconds=hold,
                label="T22: execute, then withhold the answer until the gateway gives up",
            )
        )
        log.emit(
            "fault.arm",
            f"T22: withhold the refund's answer after it executes; the gateway's "
            f"call timeout is {gateway.call_timeout_seconds:g} s and the client "
            f"waits {first_timeout:g} s",
            scenario=self.test_id,
            configuration=configuration,
            mode=FaultMode.RESPONSE_LOST_AFTER_EXECUTION.value,
            hold_seconds=hold,
        )
        wire = self.Wire(
            receipt_meta_key=self.receipt_meta_key,
            idempotency_meta_key=self.idempotency_meta_key,
            permit_meta_key=self.permit_meta_key,
            no_resend_phrase=self.no_resend_phrase,
        )
        reissue: dict[str, Any] | None = None
        with gateway.standard_endpoint_enabled():
            async with gateway.mcp_client_session(
                tenant, idempotency_key=None, event_hooks=wire.hooks()
            ) as session:
                init = await session.initialize()
                protocol_version = str(init.protocolVersion or "")
                listed = await session.list_tools()
                tool_listed = any(tool.name == GATEWAY_TOOL_ID for tool in listed.tools)

                # 1. The original: the client waits for the gateway's answer.
                first = await self._call(
                    session, refund.as_dict(), first_timeout, McpError
                )
                first_answered_at = time.time()
                log.emit(
                    "attempt.first",
                    f"T22: the original was answered {first['status']} after "
                    f"{first['latency_ms']:.0f} ms",
                    scenario=self.test_id,
                    configuration=configuration,
                    status=first["status"],
                )
                executions_at = target.ledger.execution_count(op)
                lost_at = sum(
                    1
                    for c in target.injector.crossings(operation_id=op)
                    if c.fault == FaultMode.RESPONSE_LOST_AFTER_EXECUTION.value
                    and c.reached_tool
                    and not c.delivered
                )
                applied_at = plan.applied
                at_answer = await gateway.snapshot(tenant)

                if first["channel"] == "timeout":
                    # Not re-issued: keep the session open until the original
                    # is answered, so leaving it cannot cancel the gateway.
                    first_ids = [c["jsonrpc_id"] for c in wire.calls_for(op)]
                    first_id = first_ids[0] if first_ids else None
                    deadline = time.monotonic() + drain_seconds
                    while time.monotonic() < deadline and not wire.answer_for(first_id):
                        await asyncio.sleep(0.02)
                else:
                    # 2. The re-issue: same session, same arguments, new id.
                    reissue = await self._call(
                        session, refund.as_dict(), reissue_timeout, McpError
                    )
                    log.emit(
                        "attempt.reissue",
                        f"T22: the re-issue was answered {reissue['status']} after "
                        f"{reissue['latency_ms']:.0f} ms",
                        scenario=self.test_id,
                        configuration=configuration,
                        status=reissue["status"],
                    )

                attempts = [self._attempt(target, op, wire, 0, first)]
                if reissue is not None:
                    attempts.append(self._attempt(target, op, wire, 1, reissue))
                measurements = await self.measure(target, attempts, operation_ids=[op])
                after = measurements.snapshot

                # 3. Control: different arguments, after the counters are taken.
                control = await self._call(
                    session, control_refund.as_dict(), control_timeout, McpError
                )
            after_control = await gateway.snapshot(tenant)

        return self._judge_and_report(
            target,
            op=op,
            control_op=control_op,
            log=log,
            wire=wire,
            plan=plan,
            settings_view=settings_view,
            prefix=DERIVED_KEY_PREFIX,
            protocol_version=protocol_version,
            tool_listed=tool_listed,
            first=first,
            reissue=reissue,
            first_answered_at=first_answered_at,
            control=control,
            executions_at=executions_at,
            lost_at=lost_at,
            applied_at=applied_at,
            baseline=baseline,
            at_answer=at_answer,
            measurements=measurements,
            after=after,
            after_control=after_control,
            attempts=attempts,
        )

    def _attempt(
        self,
        target: Target,
        operation_id: str,
        wire: Any,
        index: int,
        answer: dict[str, Any],
    ) -> AttemptOutcome:
        """One call made by the SDK client, in the lab's attempt shape."""
        ids = [call["jsonrpc_id"] for call in wire.calls_for(operation_id)]
        return AttemptOutcome(
            configuration=target.configuration.value,
            identity={
                "business_operation_id": operation_id,
                "idempotency_key": None,
                "jsonrpc_id": ids[index] if len(ids) > index else None,
                "transport": self.endpoint,
                "client": "reference MCP SDK",
            },
            status=answer["status"],
            client_visible_state=self._client_state(answer["status"]),
            # The reference SDK hands back a parsed protocol result, not the
            # HTTP response; the wire record in extra has the HTTP status.
            http_status=None,
            latency_ms=answer["latency_ms"],
            reason=answer["message"],
            receipt=answer["receipt"],
        )

    def _judge_and_report(self, target: Target, **seen: Any) -> ConfigurationResult:
        op: str = seen["op"]
        control_op: str = seen["control_op"]
        wire = seen["wire"]
        prefix: str = seen["prefix"]
        baseline = seen["baseline"]
        at_answer = seen["at_answer"]
        after = seen["after"]
        after_control = seen["after_control"]
        first: dict[str, Any] = seen["first"]
        reissue: dict[str, Any] | None = seen["reissue"]
        control: dict[str, Any] = seen["control"]

        def new_rows(
            snapshot: Any, earlier: Any, name: str, key: str
        ) -> list[dict[str, Any]]:
            known = {row[key] for row in getattr(earlier, name)}
            return [row for row in getattr(snapshot, name) if row[key] not in known]

        def rows(
            snapshot: Any, name: str, key: str, ids: set[str]
        ) -> list[dict[str, Any]]:
            return [row for row in getattr(snapshot, name) if row[key] in ids]

        attempts_at = new_rows(at_answer, baseline, "attempts", "attempt_id")
        receipts_at = new_rows(at_answer, baseline, "receipts", "receipt_id")
        records_at = new_rows(at_answer, baseline, "idempotency_records", "record_id")
        permits_at = new_rows(at_answer, baseline, "permits", "permit_id")
        debits_at = new_rows(at_answer, baseline, "debits", "entry_id")
        refunds_at = new_rows(at_answer, baseline, "refunds", "entry_id")
        created_by_reissue = sum(
            len(new_rows(after, at_answer, name, key))
            for name, key in (
                ("attempts", "attempt_id"),
                ("receipts", "receipt_id"),
                ("idempotency_records", "record_id"),
                ("permits", "permit_id"),
                ("debits", "entry_id"),
                ("refunds", "entry_id"),
            )
        )
        original_ids = {
            "attempts": ("attempt_id", {a["attempt_id"] for a in attempts_at}),
            "receipts": ("receipt_id", {r["receipt_id"] for r in receipts_at}),
            "idempotency_records": ("record_id", {r["record_id"] for r in records_at}),
            "permits": ("permit_id", {p["permit_id"] for p in permits_at}),
        }
        original_rows_unchanged = all(
            rows(after, name, key, ids) == rows(at_answer, name, key, ids)
            for name, (key, ids) in original_ids.items()
        )
        control_records = new_rows(
            after_control, after, "idempotency_records", "record_id"
        )
        control_receipts = new_rows(after_control, after, "receipts", "receipt_id")

        crossings = target.injector.crossings(operation_id=op)
        effects = [e for e in target.ledger.effects() if e.operation_id == op]
        record_keys = [row["idempotency_key"] for row in records_at]
        derived = [key for key in record_keys if key.startswith(prefix)]
        record_key = derived[0] if len(derived) == 1 else None
        forwarded = {c.idempotency_key for c in crossings} | {
            e.idempotency_key for e in effects
        }
        first_receipt = first["receipt"] or {}
        receipt_ids = [row["receipt_id"] for row in receipts_at]
        attempt = attempts_at[0] if len(attempts_at) == 1 else None
        completed_epoch = self._epoch(attempt.get("completed_at")) if attempt else None
        first_answered_at = seen["first_answered_at"]
        after_completion_ms = (
            round((first_answered_at - completed_epoch) * 1000, 1)
            if first_answered_at is not None and completed_epoch is not None
            else None
        )
        reissue_receipt = (reissue or {}).get("receipt") or {}
        control_receipt = control["receipt"] or {}
        control_keys = [row["idempotency_key"] for row in control_records]
        permit_spend_at = {p["permit_id"]: p["spent_credits"] for p in permits_at}
        permit_spend_after = {
            p["permit_id"]: p["spent_credits"]
            for p in rows(after, "permits", "permit_id", set(permit_spend_at))
        }

        observed = self.Observed(
            tool_listed=seen["tool_listed"],
            keyed_calls=wire.keyed_calls(),
            call_ids=tuple(call["jsonrpc_id"] for call in wire.calls_for(op)),
            first_channel=first["channel"],
            first_status=first["status"],
            first_is_error=first["is_error"],
            first_refusal_code=first["code"],
            first_refusal_message=first["message"],
            plan_applied=seen["applied_at"],
            lost_crossings_at_answer=seen["lost_at"],
            executions_at_answer=seen["executions_at"],
            attempts_at_answer=len(attempts_at),
            attempt_state_at_answer=attempt["state"] if attempt else None,
            attempt_completed_at_answer=completed_epoch is not None,
            receipt_outcomes_at_answer=tuple(row["outcome"] for row in receipts_at),
            first_receipt_matches_gateway=len(receipt_ids) == 1
            and first_receipt.get("receipt_id") == receipt_ids[0],
            first_dispatch_matches_attempt=attempt is not None
            and first["dispatch_attempt_id"] == attempt["attempt_id"],
            records_at_answer=len(records_at),
            derived_record_completed_at_answer=record_key is not None
            and all(row["completed"] for row in records_at),
            debits_at_answer=len(debits_at),
            refunds_at_answer=len(refunds_at),
            permits_at_answer=len(permits_at),
            receipt_permit_matches=len(receipts_at) == 1
            and receipts_at[0]["permit_id"] in {p["permit_id"] for p in permits_at},
            reissue_sent=reissue is not None,
            answered_after_completion_ms=after_completion_ms,
            reissue_channel=reissue["channel"] if reissue else None,
            reissue_status=reissue["status"] if reissue else None,
            reissue_is_error=reissue["is_error"] if reissue else None,
            reissue_receipt_matches=bool(reissue_receipt.get("receipt_id"))
            and reissue_receipt.get("receipt_id") == first_receipt.get("receipt_id")
            and receipt_ids == [reissue_receipt.get("receipt_id")],
            reissue_dispatch_matches=reissue is not None
            and reissue["dispatch_attempt_id"] is not None
            and reissue["dispatch_attempt_id"] == first["dispatch_attempt_id"],
            new_rows_from_reissue=created_by_reissue,
            original_rows_unchanged=original_rows_unchanged,
            balance_unchanged=after.wallet_balance == at_answer.wallet_balance,
            permit_spend_unchanged=permit_spend_after == permit_spend_at,
            executions=len(effects),
            crossings=len(crossings),
            reached_tool=sum(1 for c in crossings if c.reached_tool),
            forwarded_key_matches_record=record_key is not None
            and forwarded == {record_key},
            control_executions=target.ledger.execution_count(control_op),
            control_crossings=target.injector.dispatch_count(control_op),
            control_success=control["status"] == "success",
            control_receipt_distinct=bool(control_receipt.get("receipt_id"))
            and control_receipt.get("receipt_id") not in receipt_ids
            and len(control_receipts) == 1,
            control_record_distinct=len(control_keys) == 1
            and control_keys[0].startswith(prefix)
            and control_keys[0] not in record_keys,
        )
        premise_errors, failures = self.judge(observed)
        if premise_errors:
            verdict = Verdict.ERROR
        elif failures:
            verdict = Verdict.FAIL
        else:
            verdict = Verdict.PASS
        ids = list(observed.call_ids)
        observation = self._observation(
            observed,
            verdict=verdict,
            premise_errors=premise_errors,
            failures=failures,
            ids=ids,
            prefix=prefix,
            protocol_version=seen["protocol_version"],
        )
        risks = []
        if any(
            answer["status"] == self.uncertain and not answer["says_no_resend"]
            for answer in (first, reissue)
            if answer is not None
        ):
            risks.append(
                "An answer did not carry the gateway's 'Do not resend' text; the "
                "verdict does not depend on that copy."
            )
        if reissue and reissue["latency_ms"] > self.slow_reissue_ms:
            risks.append(
                f"The re-issue took {reissue['latency_ms']:.0f} ms, which suggests "
                "it waited instead of replaying a completed result."
            )
        if verdict is Verdict.PASS:
            risks.append(
                "A re-issue after the window, or one sent with a new client key, "
                "runs and bills again by design; only the answer's text guards it."
            )

        extra = {
            **seen["settings_view"],
            "operation_id": op,
            "control_operation_id": control_op,
            "fault_plan": {
                **seen["plan"].as_dict(),
                "applied_to_first_attempt": seen["applied_at"] == 1,
            },
            "negotiated_protocol_version": seen["protocol_version"],
            "wire": wire.entries,
            "first_jsonrpc_id": ids[0] if ids else None,
            "reissue_jsonrpc_id": ids[1] if len(ids) > 1 else None,
            "jsonrpc_ids_differ": len(set(ids)) == len(ids) == 2,
            "client_idempotency_key_sent": observed.keyed_calls > 0,
            "first_answer": self._answer_view(first),
            "reissue": self._answer_view(reissue) if reissue else None,
            "state_at_answer": {
                "effect_ledger_executions": seen["executions_at"],
                "withheld_answers_at_fault_layer": seen["lost_at"],
                "fault_applied": seen["applied_at"],
                "gateway_attempt_states": [a["state"] for a in attempts_at],
                "attempt_error_code": attempt["error_code"] if attempt else None,
                "receipt_outcomes": list(observed.receipt_outcomes_at_answer),
                "receipt_credits_charged": [r["credits_charged"] for r in receipts_at],
                "record_status_codes": [r["status_code"] for r in records_at],
                "debits": len(debits_at),
                "refunds": len(refunds_at),
                "permits": len(permits_at),
                "wallet_balance": at_answer.wallet_balance,
            },
            "original_answered_after_recorded_ms": after_completion_ms,
            "changes_from_reissue": {
                "new_rows": created_by_reissue,
                "original_rows_unchanged": original_rows_unchanged,
                "wallet_balance_unchanged": observed.balance_unchanged,
                "permit_spend_unchanged": observed.permit_spend_unchanged,
            },
            "same_receipt_for_both_ids": observed.reissue_receipt_matches,
            "same_dispatch_attempt_for_both_ids": observed.reissue_dispatch_matches,
            "derived_key_prefix_observed": record_key[: len(prefix)]
            if record_key
            else None,
            "governed_idempotency_record_key": record_key,
            "forwarded_keys_seen_downstream": sorted(k for k in forwarded if k),
            "forwarded_key_matches_record": observed.forwarded_key_matches_record,
            "auto_permit_ids": [p["permit_id"] for p in permits_at],
            "receipt_permit_id": receipts_at[0]["permit_id"]
            if len(receipts_at) == 1
            else None,
            "effect_ledger_execution_count": observed.executions,
            "fault_layer_downstream_requests": observed.crossings,
            "fault_layer_requests_reaching_tool": observed.reached_tool,
            "fault_layer_requests_delivered": sum(1 for c in crossings if c.delivered),
            "gateway_debits": len(debits_at),
            "gateway_refunds": len(refunds_at),
            "dispatch_attempt_states": [
                a["state"] for a in new_rows(after, baseline, "attempts", "attempt_id")
            ],
            "distinct_arguments_control": {
                "operation_id": control_op,
                "status": control["status"],
                "receipt_id": control_receipt.get("receipt_id"),
                "receipt_outcome": control_receipt.get("outcome"),
                "downstream_executions": observed.control_executions,
                "downstream_requests": observed.control_crossings,
                "governed_record_key": control_keys[0]
                if len(control_keys) == 1
                else None,
                "debits_after_control": after_control.debit_count
                - baseline.debit_count,
                "receipts_after_control": after_control.receipt_count
                - baseline.receipt_count,
            },
            "counters_measured_before_control": True,
            "observed": asdict(observed),
            "premise_errors": premise_errors,
            "verdict_failures": failures,
        }
        seen["log"].emit(
            "verdict",
            f"T22 {target.configuration.value}: {verdict.value}",
            scenario=self.test_id,
            configuration=target.configuration.value,
            verdict=verdict.value,
        )
        return self.result(
            target,
            verdict=verdict,
            observation=observation,
            measurements=seen["measurements"],
            attempts=seen["attempts"],
            remaining_risks=risks,
            extra=extra,
        )

    @staticmethod
    def _answer_view(answer: dict[str, Any]) -> dict[str, Any]:
        receipt = answer["receipt"] or {}
        return {
            "channel": answer["channel"],
            "status": answer["status"],
            "is_error": answer["is_error"],
            "receipt_id": receipt.get("receipt_id"),
            "receipt_outcome": receipt.get("outcome"),
            "dispatch_attempt_id": answer["dispatch_attempt_id"],
            "says_no_resend": answer["says_no_resend"],
            "latency_ms": round(answer["latency_ms"], 1),
            "jsonrpc_code": answer["code"],
            "message": answer["message"],
        }

    @staticmethod
    def _observation(
        o: UnkeyedMcpReissueAfterUncertain.Observed,
        *,
        verdict: Verdict,
        premise_errors: list[str],
        failures: list[str],
        ids: list[Any],
        prefix: str,
        protocol_version: str,
    ) -> str:
        if premise_errors:
            return (
                "This run did not measure the scenario. Premise not met: "
                + "; ".join(premise_errors)
                + "."
            )
        cls = UnkeyedMcpReissueAfterUncertain
        first_id = ids[0] if ids else "?"
        second_id = ids[1] if len(ids) > 1 else "?"
        sent = (
            f"The reference MCP SDK client (protocol {protocol_version}) sent an "
            f"unkeyed tools/call with JSON-RPC id {first_id}"
        )
        if o.first_channel == "timeout":
            text = f"{sent} and got no answer within its wait. "
        elif (
            o.first_channel == "jsonrpc_error"
            and o.first_status not in cls.charged_outcomes
        ):
            text = (
                f"{sent}; the gateway answered JSON-RPC error "
                f"{o.first_refusal_code} {o.first_refusal_message}. "
            )
        else:
            text = (
                f"{sent}; the tool executed and its answer never came back, and "
                f"the gateway answered {o.first_status}. "
            )
        if verdict is Verdict.PASS:
            return (
                text + f"The client sent the same call again with JSON-RPC id "
                f"{second_id}, again with no key. The gateway resolved it to the "
                f"original's derived key ({prefix}...) and replayed the stored "
                "outcome: the re-issue was told delivery_uncertain under the same "
                "receipt and dispatch attempt. It created no attempt, receipt, "
                "governed record, permit, debit or refund, and changed none of the "
                "original's. Independent instruments: the effect ledger recorded "
                f"{o.executions} execution(s) and the fault layer {o.crossings} "
                "request(s) into the tool, none of them answered. "
                f"Gateway-reported: {o.debits_at_answer} debit(s) kept and "
                f"{o.refunds_at_answer} refund(s). A control with different "
                "arguments executed once under its own derived key."
            )
        return text + "Guarantee not met: " + "; ".join(failures) + "."
