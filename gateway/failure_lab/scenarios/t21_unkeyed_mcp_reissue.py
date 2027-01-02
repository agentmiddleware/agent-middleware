"""Test 21 -- Unkeyed MCP re-issue with a new JSON-RPC id."""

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
from failure_lab.gateway import GATEWAY_TOOL_ID
from failure_lab.scenarios.base import (
    REFUSED_STATUSES,
    ConfigurationResult,
    EventLog,
    Scenario,
    Timing,
    Verdict,
)


class UnkeyedMcpReissue(Scenario):
    """T21: a standard MCP client stops waiting and re-issues with a new id.

    MCP revision 2026-07-28 says a broken response stream loses the in-flight
    request and the client re-issues it as a new request with a new request
    id. A client that sends no idempotency key then gives the gateway nothing
    to match on except the call itself. For that case the gateway derives a
    key from the caller, the tool and the canonical arguments, deliberately
    leaving the JSON-RPC id out (app/services/mcp_retry_key.py), and both
    requests resolve to one slot and one auto permit inside the effective
    unkeyed retry window.

    Procedure, per gateway configuration: the reference MCP SDK client opens
    one session to ``POST /mcp`` and sends the refund unkeyed. The downstream
    executes it and holds the answer (``FaultMode.DELAYED``, below the
    gateway's own call timeout). The client stops waiting through the SDK's
    read timeout, which abandons the wait without cancelling the request.
    Once independent instruments show the tool ran and its answer is still
    held, the client sends the same call again in the same session, so the
    SDK gives it a new JSON-RPC id. A control with different arguments
    follows, after the counters are taken.

    The session stays open until the abandoned request has been answered.
    Leaving it, or cancelling the task that owns the request, would cancel
    the gateway mid-dispatch under the in-process transport: that measures
    the harness, not the gateway.

    VERDICT RULES
    -------------
    PASS needs one execution (effect ledger), one crossing that reached the
    tool (fault layer), and, gateway-reported, one sent attempt, one debit,
    no refund, one success receipt that the re-issue received, one auto
    permit, and one completed governed record under a derived key that the
    downstream also saw. The control must execute once under its own derived
    key. A run where a key, permit or intent went out on the wire, the
    original was answered with a result before the client gave up, the
    original was not in flight with its answer held, or the hold did not
    complete is ERROR, and so is a refusal of the original for a reason this
    scenario does not measure (the lab's posture), so a broken harness cannot
    match the expected PASS. A refusal of the original by the derived-key
    path (no key derived, its retry slot busy, or its key in conflict), or an
    internal error, is FAIL.
    """

    test_id = "T21"
    title = "Unkeyed MCP re-issue with a new JSON-RPC id"
    claim = (
        "When a standard MCP client stops waiting for an unkeyed tools/call "
        "and re-issues it with a new JSON-RPC id inside the effective unkeyed "
        "retry window (120 seconds by default), the gateway does not run it "
        "again: one dispatch, one debit, and the original receipt returned to "
        "the re-issue."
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
        "The scenario scripts the re-issue. The reference MCP SDK this gateway "
        "pins (below version 2) never re-issues a request on its own. The "
        "model is the MCP 2026-07-28 rule that a client re-issues a request "
        "whose response stream broke, with a new request id, and this gateway "
        "does not negotiate that revision.",
        "The lost response is the client giving up through the SDK read "
        "timeout, not a broken connection, so the gateway keeps working on "
        "the original call. MCP 2025-11-25 says a disconnection should not be "
        "read as a cancellation. Under 2026-07-28, closing the stream cancels "
        "the request and the server should stop work on it; that path is not "
        "measured.",
        "The re-issue arrives inside the effective unkeyed retry window, the "
        "smaller of MCP_UNKEYED_RETRY_WINDOW_SECONDS (default 300) and "
        "STANDARD_MCP_PERMIT_TTL_SECONDS (default 120). An identical unkeyed "
        "call after the window runs and bills again by design.",
        "The original call settles as a success. A re-issue after the gateway "
        "recorded delivery_uncertain is a separate case, not measured here; "
        "in that case the gateway's own answer tells the model not to resend.",
        "The same derived key also merges two deliberately identical unkeyed "
        "calls inside the window, so a client that means to repeat a call "
        "must send its own key. This scenario measures only the retry side of "
        "that trade.",
        "That the re-issue waited for the original rather than replaying a "
        "record the original had already completed is inferred from the time "
        "between the re-issue and the original's completion, not measured.",
        "One process, one event loop, the in-process ASGI transport and "
        "SQLite. The standard client's calls are not journaled, so the "
        "independent read back does not cover them.",
    )

    # Defaults, read through ``self.options``. Class attributes, so a change
    # to any of them changes this scenario's definition hash.
    delay_ms = 1200
    abandon_after_seconds = 0.25
    reissue_timeout_seconds = 45.0
    gate_seconds = 10.0
    drain_seconds = 10.0
    control_timeout_seconds = 30.0
    minimum_window_seconds = 30
    timeout_margin_seconds = 0.5
    wait_margin_seconds = 2.0
    narrow_lead_ms = 300.0
    #: What the reference SDK raises when its read timeout expires
    #: (``httpx.codes.REQUEST_TIMEOUT``).
    sdk_read_timeout_code = 408
    in_progress_code = -32005
    internal_error_code = -32603
    #: Refusals of the original that are this scenario's finding (FAIL). The
    #: gateway declining to derive a key for an unkeyed mutating call, and
    #: the two answers only its derived-key machinery can give the original
    #: once the wire shows no key (its retry lock, fenced auto-permit mint or
    #: governed record for this run's fresh arguments). Any other refusal
    #: comes from the lab's posture and reads ERROR.
    refusals_under_test = (
        "idempotency_key_required",
        "idempotency_in_progress",
        "idempotency_key_reused",
    )
    receipt_meta_key = "io.agentmiddleware/receipt"
    idempotency_meta_key = "io.agentmiddleware/idempotency_key"
    permit_meta_key = "io.agentmiddleware/permit_id"
    endpoint = "POST /mcp"
    guarantee_scope = (
        "Within the effective unkeyed retry window, an unkeyed mutating "
        "tools/call on POST /mcp with the same wallet, API key, verified "
        "principal, tool and canonical arguments resolves to one derived key "
        "and one auto permit, whatever its JSON-RPC id, unless the stored "
        "result is a refunded pre-dispatch failure, which rolls forward to the "
        "next attempt slot (docs/failure-semantics.md, "
        "docs/concepts/request-keys.md)."
    )

    class Wire:
        """What crossed the wire between the client and ``POST /mcp``.

        Records which key sources a request carried (presence only, never the
        key), its JSON-RPC id, method and operation id, and what came back. No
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
        ) -> None:
            self.entries: list[dict[str, Any]] = []
            self._origin = time.monotonic()
            self._receipt_meta_key = receipt_meta_key
            self._idempotency_meta_key = idempotency_meta_key
            self._permit_meta_key = permit_meta_key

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
        """Counts and comparisons the verdict is computed from.

        Derived in :meth:`run_configuration` from the instruments and the
        product's own records, so the judge never handles a product record.
        """

        tool_listed: bool
        keyed_calls: int
        call_ids: tuple[Any, ...]
        #: ``abandoned`` (the SDK read timeout fired), ``answered`` (a result
        #: came back before the client gave up) or ``refused`` (the gateway
        #: answered the original with an error).
        first_call: str
        first_refusal_code: int | None
        first_refusal_message: str | None
        executions_at_reissue: int
        crossings_at_reissue: int
        plan_applied: int
        sent_attempts_at_reissue: int
        receipts_at_reissue: int
        reissue_lead_ms: float | None
        delayed_crossings: int
        uncertain_outcome: bool
        #: The re-issue's outcome: a receipt outcome, ``in_progress``,
        #: ``timeout``, ``denied`` or ``error``.
        reissue_status: str
        reissue_is_error: bool | None
        reissue_receipt_matches: bool
        late_answer_seen: bool
        late_answer_matches: bool | None
        executions: int
        crossings: int
        reached_tool: int
        sent_attempts: int
        debits: int
        refunds: int
        receipt_outcomes: tuple[str, ...]
        permits_minted: int
        receipt_permit_matches: bool
        new_records: int
        derived_records: int
        records_completed: bool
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
        delay_seconds: float,
        call_timeout_seconds: float,
        timeout_margin_seconds: float,
        abandon_after_seconds: float,
        in_progress_wait_seconds: float,
        wait_margin_seconds: float,
        reissue_timeout_seconds: float,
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
        if delay_seconds > call_timeout_seconds - timeout_margin_seconds:
            problems.append(
                f"the downstream hold ({delay_seconds:g} s) is not at least "
                f"{timeout_margin_seconds:g} s inside the gateway's call timeout "
                f"({call_timeout_seconds:g} s), so the original could settle as "
                "delivery_uncertain"
            )
        if abandon_after_seconds >= delay_seconds:
            problems.append(
                f"the client gives up after {abandon_after_seconds:g} s, not "
                f"before the downstream answers ({delay_seconds:g} s), so no "
                "response would be lost"
            )
        if in_progress_wait_seconds <= delay_seconds + wait_margin_seconds:
            problems.append(
                f"the gateway's bounded wait for an in-flight upstream call "
                f"({in_progress_wait_seconds:g} s) is not longer than the hold "
                f"plus {wait_margin_seconds:g} s, so an in_progress answer would "
                "be documented behaviour, not a finding"
            )
        if reissue_timeout_seconds <= in_progress_wait_seconds:
            problems.append(
                f"the client's patience for the re-issue "
                f"({reissue_timeout_seconds:g} s) is not longer than the "
                f"gateway's bounded wait ({in_progress_wait_seconds:g} s)"
            )
        return problems

    @staticmethod
    def judge(observed: UnkeyedMcpReissue.Observed) -> tuple[list[str], list[str]]:
        """Return ``(premise_errors, verdict_failures)``.

        Premise errors mean the run did not measure the scenario (ERROR).
        Verdict failures mean the gateway did not hold the property (FAIL).
        """
        o = observed
        premise: list[str] = []
        # What the harness sent is checked first: a refusal caused by a key,
        # permit or intent the harness put on the wire is the harness's fault.
        if not o.tool_listed:
            premise.append("the refund tool was not listed to the client")
        if o.keyed_calls:
            premise.append(
                f"{o.keyed_calls} tools/call request(s) carried a key, a permit "
                "or an intent, so the derived-key path was not what ran"
            )
        if len(o.call_ids) != 2 or None in o.call_ids or len(set(o.call_ids)) != 2:
            premise.append(
                f"the wire shows JSON-RPC ids {list(o.call_ids)} for the "
                "operation, not two distinct ids"
            )
        if premise:
            return premise, []
        if o.first_call == "refused":
            refusal = f"{o.first_refusal_code} {o.first_refusal_message}"
            if o.first_refusal_code == UnkeyedMcpReissue.internal_error_code:
                return [], [
                    "the gateway failed the original unkeyed tools/call with an "
                    f"internal error ({refusal}) although the preconditions for "
                    "a derived key held"
                ]
            if o.first_refusal_message in UnkeyedMcpReissue.refusals_under_test:
                return [], [
                    "the gateway refused the original unkeyed tools/call "
                    f"({refusal}) although the preconditions for a derived key "
                    "held"
                ]
            return [
                f"the original was refused ({refusal}) for a reason this "
                "scenario does not measure, so the lab's posture, not the "
                "derived key, decided it"
            ], []
        if o.first_call != "abandoned":
            premise.append(
                "nothing was lost: the original call was answered with a result "
                "before the client gave up"
            )
        if o.reissue_status == "timeout":
            premise.append(
                "the client gave up on the re-issue before the gateway answered it"
            )
        if (
            o.executions_at_reissue != 1
            or o.crossings_at_reissue != 0
            or o.plan_applied != 1
            or o.sent_attempts_at_reissue != 1
            or o.receipts_at_reissue != 0
        ):
            premise.append(
                "the original was not in flight with its answer held when the "
                "re-issue was sent (effect ledger "
                f"{o.executions_at_reissue}, fault layer crossings "
                f"{o.crossings_at_reissue}, fault applied {o.plan_applied}, "
                f"sent attempts {o.sent_attempts_at_reissue}, receipts "
                f"{o.receipts_at_reissue}; want 1, 0, 1, 1, 0)"
            )
        if o.reissue_lead_ms is not None and o.reissue_lead_ms <= 0:
            premise.append(
                "the original had already completed when the re-issue was sent, "
                "so this run would measure a replay after completion"
            )
        if o.delayed_crossings != 1:
            premise.append(
                f"{o.delayed_crossings} held answer(s) completed at the fault "
                "layer, want 1: the hold was cut short, by the gateway's call "
                "timeout or by a cancellation"
            )
        if o.uncertain_outcome:
            premise.append(
                "the original settled as delivery_uncertain, so this run "
                "measured a re-issue after an uncertain outcome, a different case"
            )
        if premise:
            return premise, []

        failures: list[str] = []
        if o.reissue_lead_ms is None:
            failures.append(
                "the original's dispatch attempt recorded no completion time"
            )
        if o.executions != 1:
            failures.append(
                f"downstream executions (effect ledger) = {o.executions}, want 1"
            )
        if o.crossings != 1 or o.reached_tool != 1:
            failures.append(
                f"requests into the tool (fault layer) = {o.crossings}, reaching "
                f"it {o.reached_tool}, want 1: the gateway dispatched the "
                "re-issue again"
            )
        if o.sent_attempts != 1 or o.debits != 1 or o.refunds != 0:
            failures.append(
                f"gateway-reported sent attempts {o.sent_attempts}, debits "
                f"{o.debits}, refunds {o.refunds}, want 1, 1, 0"
            )
        if o.receipt_outcomes != ("success",):
            failures.append(
                f"gateway-reported receipts {list(o.receipt_outcomes)}, want one "
                "success receipt"
            )
        if o.reissue_status == "in_progress":
            failures.append(
                "the re-issue was answered idempotency_in_progress although the "
                "original settled well inside the gateway's bounded wait for an "
                "upstream call ('Upstream calls wait a bounded window for the "
                "winner', docs/failure-semantics.md)"
            )
        elif o.reissue_is_error is not False or not o.reissue_receipt_matches:
            failures.append(
                f"the re-issue got {o.reissue_status}"
                + (" as an error result" if o.reissue_is_error else "")
                + ", not the original success receipt"
            )
        if o.late_answer_seen and o.late_answer_matches is False:
            failures.append(
                "the abandoned request and the re-issue were answered with "
                "different receipts"
            )
        if o.permits_minted != 1 or not o.receipt_permit_matches:
            failures.append(
                f"{o.permits_minted} auto permit(s) minted for one call, want 1 "
                "shared by both JSON-RPC ids"
            )
        if (
            o.new_records != 1
            or o.derived_records != 1
            or not o.records_completed
            or not o.forwarded_key_matches_record
        ):
            failures.append(
                f"{o.new_records} new governed record(s), {o.derived_records} "
                "under a derived mcp-retry- key, want exactly one, completed, "
                "whose key the downstream also saw"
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
                f"{o.control_crossings}, success {o.control_success}), so a join "
                "cannot be told apart from unkeyed calls no longer dispatching"
            )
        return [], failures

    @staticmethod
    def _status_for(
        message: str | None, code: int | None, receipt: dict[str, Any] | None
    ) -> str:
        if receipt and isinstance(receipt.get("outcome"), str):
            return str(receipt["outcome"])
        if message == "idempotency_in_progress" or code == -32005:
            return "in_progress"
        if code == -32003:
            return "denied"
        return "error"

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
        delay_ms = int(self.options.get("delay_ms", self.delay_ms))
        delay_seconds = delay_ms / 1000
        abandon = float(
            self.options.get("abandon_after_seconds", self.abandon_after_seconds)
        )
        reissue_timeout = float(
            self.options.get("reissue_timeout_seconds", self.reissue_timeout_seconds)
        )
        gate_seconds = float(self.options.get("gate_seconds", self.gate_seconds))
        drain_seconds = float(self.options.get("drain_seconds", self.drain_seconds))
        control_timeout = float(
            self.options.get("control_timeout_seconds", self.control_timeout_seconds)
        )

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
        op, refund = self.refund("pay_t21")
        control_op, control_refund = self.refund("pay_t21_control")
        settings_view = {
            "unkeyed_retry_window_seconds": settings.MCP_UNKEYED_RETRY_WINDOW_SECONDS,
            "standard_mcp_permit_ttl_seconds": settings.STANDARD_MCP_PERMIT_TTL_SECONDS,
            "effective_unkeyed_retry_window_seconds": window,
            "gateway_in_progress_wait_seconds": in_progress_wait,
            "gateway_call_timeout_seconds": gateway.call_timeout_seconds,
            "downstream_hold_ms": delay_ms,
            "client_abandon_after_seconds": abandon,
            "reissue_timeout_seconds": reissue_timeout,
            "mcp_sdk_version": package_version("mcp"),
            "sdk_latest_protocol_version": LATEST_PROTOCOL_VERSION,
            "reissue_rule_revision": "2026-07-28",
            "gateway_guarantee_scope": self.guarantee_scope,
        }
        problems = self.preconditions(
            window_seconds=window,
            minimum_window_seconds=self.minimum_window_seconds,
            tool_registered=record is not None,
            tool_read_only=bool(record.get("read_only"))
            if record is not None
            else False,
            delay_seconds=delay_seconds,
            call_timeout_seconds=gateway.call_timeout_seconds,
            timeout_margin_seconds=self.timeout_margin_seconds,
            abandon_after_seconds=abandon,
            in_progress_wait_seconds=in_progress_wait,
            wait_margin_seconds=self.wait_margin_seconds,
            reissue_timeout_seconds=reissue_timeout,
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
                mode=FaultMode.DELAYED,
                operation_id=op,
                remaining=1,
                delay_ms=delay_ms,
                label="T21: execute, then hold the answer while the client stops waiting",
            )
        )
        log.emit(
            "fault.arm",
            f"T21: hold the refund's answer {delay_ms} ms after it executes; the "
            f"gateway's call timeout is {gateway.call_timeout_seconds:g} s",
            scenario=self.test_id,
            configuration=configuration,
            mode=FaultMode.DELAYED.value,
            delay_ms=delay_ms,
        )
        wire = self.Wire(
            receipt_meta_key=self.receipt_meta_key,
            idempotency_meta_key=self.idempotency_meta_key,
            permit_meta_key=self.permit_meta_key,
        )
        with gateway.standard_endpoint_enabled():
            async with gateway.mcp_client_session(
                tenant, idempotency_key=None, event_hooks=wire.hooks()
            ) as session:
                init = await session.initialize()
                protocol_version = str(init.protocolVersion or "")
                listed = await session.list_tools()
                tool_listed = any(tool.name == GATEWAY_TOOL_ID for tool in listed.tools)

                # 1. The original: the client stops waiting, the request goes on.
                first_timing = Timing.start()
                first_code: int | None = None
                first_message: str | None = None
                first_answered = False
                try:
                    await session.call_tool(
                        GATEWAY_TOOL_ID,
                        refund.as_dict(),
                        read_timeout_seconds=timedelta(seconds=abandon),
                    )
                    first_answered = True
                except McpError as exc:
                    first_code = exc.error.code
                    first_message = exc.error.message
                first_latency = first_timing.elapsed_ms
                log.emit(
                    "client.abandon",
                    f"T21: the client stopped waiting after {first_latency:.0f} ms "
                    "without cancelling the request",
                    scenario=self.test_id,
                    configuration=configuration,
                    sdk_error_code=first_code,
                )

                # 2. Wait until the tool has run, or the gateway has answered.
                first_ids = [call["jsonrpc_id"] for call in wire.calls_for(op)]
                first_id = first_ids[0] if first_ids else None
                deadline = time.monotonic() + gate_seconds
                while time.monotonic() < deadline:
                    if target.ledger.execution_count(op) >= 1 or wire.answer_for(
                        first_id
                    ):
                        break
                    await asyncio.sleep(0.02)
                executions_at = target.ledger.execution_count(op)
                crossings_at = target.injector.dispatch_count(op)
                applied_at = plan.applied
                at_reissue = await gateway.snapshot(tenant)
                early_answer = wire.answer_for(first_id)

                # 3. The re-issue: same session, same arguments, new id, no key.
                reissue_sent_at = time.time()
                reissue_timing = Timing.start()
                reissue_receipt: dict[str, Any] | None = None
                reissue_is_error: bool | None = None
                reissue_code: int | None = None
                reissue_message: str | None = None
                reissue_refund: dict[str, Any] | None = None
                try:
                    reissued = await session.call_tool(
                        GATEWAY_TOOL_ID,
                        refund.as_dict(),
                        read_timeout_seconds=timedelta(seconds=reissue_timeout),
                    )
                    reissue_is_error = bool(reissued.isError)
                    meta = reissued.meta if isinstance(reissued.meta, dict) else {}
                    found = meta.get(self.receipt_meta_key)
                    reissue_receipt = found if isinstance(found, dict) else None
                    structured = reissued.structuredContent
                    reissue_refund = (
                        structured if isinstance(structured, dict) else None
                    )
                    reissue_status = self._status_for(
                        meta.get("outcome"), None, reissue_receipt
                    )
                except McpError as exc:
                    reissue_code = exc.error.code
                    reissue_message = exc.error.message
                    data = exc.error.data if isinstance(exc.error.data, dict) else {}
                    found = data.get("receipt")
                    reissue_receipt = found if isinstance(found, dict) else None
                    reissue_status = (
                        "timeout"
                        if reissue_code == self.sdk_read_timeout_code
                        else self._status_for(
                            reissue_message, reissue_code, reissue_receipt
                        )
                    )
                reissue_latency = reissue_timing.elapsed_ms

                # 4. Keep the session open until the abandoned request is answered.
                deadline = time.monotonic() + drain_seconds
                while time.monotonic() < deadline and not wire.answer_for(first_id):
                    await asyncio.sleep(0.02)
                late_answer = wire.answer_for(first_id)

                if first_code == self.sdk_read_timeout_code:
                    first_status, first_state = "timeout", "no_information"
                    first_reason = (
                        f"the client stopped waiting after {abandon:g} s; the "
                        "request was not cancelled"
                    )
                elif first_answered:
                    first_status, first_state = "succeeded", "confirmed_success"
                    first_reason = "answered before the client gave up"
                else:
                    first_status = self._status_for(first_message, first_code, None)
                    first_state = (
                        "confirmed_rejected"
                        if first_status in REFUSED_STATUSES
                        else "no_information"
                    )
                    first_reason = first_message
                abandoned = self._attempt(
                    target,
                    op,
                    jsonrpc_id=first_id,
                    status=first_status,
                    client_visible_state=first_state,
                    latency_ms=first_latency,
                    reason=first_reason,
                )
                reissue_ids = [call["jsonrpc_id"] for call in wire.calls_for(op)]
                reissue = self._attempt(
                    target,
                    op,
                    jsonrpc_id=reissue_ids[1] if len(reissue_ids) > 1 else None,
                    status=reissue_status,
                    client_visible_state=(
                        "confirmed_success"
                        if reissue_status == "success" and not reissue_is_error
                        else "explicit_uncertain"
                        if reissue_status == "delivery_uncertain"
                        else "no_information"
                        if reissue_status in ("timeout", "in_progress", "error")
                        else "confirmed_rejected"
                    ),
                    latency_ms=reissue_latency,
                    receipt=reissue_receipt,
                    refund=reissue_refund,
                    reason=reissue_message,
                )
                measurements = await self.measure(
                    target, [abandoned, reissue], operation_ids=[op]
                )
                after = measurements.snapshot

                # 5. Control: different arguments, after the counters are taken.
                control_receipt: dict[str, Any] | None = None
                control_status = "error"
                try:
                    controlled = await session.call_tool(
                        GATEWAY_TOOL_ID,
                        control_refund.as_dict(),
                        read_timeout_seconds=timedelta(seconds=control_timeout),
                    )
                    meta = controlled.meta if isinstance(controlled.meta, dict) else {}
                    found = meta.get(self.receipt_meta_key)
                    control_receipt = found if isinstance(found, dict) else None
                    control_status = self._status_for(
                        meta.get("outcome"), None, control_receipt
                    )
                except McpError as exc:
                    control_status = self._status_for(
                        exc.error.message, exc.error.code, None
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
            first_code=first_code,
            first_message=first_message,
            first_answered=first_answered,
            first_latency=first_latency,
            early_answer=early_answer,
            late_answer=late_answer,
            executions_at=executions_at,
            crossings_at=crossings_at,
            applied_at=applied_at,
            baseline=baseline,
            at_reissue=at_reissue,
            reissue_sent_at=reissue_sent_at,
            reissue_status=reissue_status,
            reissue_is_error=reissue_is_error,
            reissue_receipt=reissue_receipt,
            reissue_code=reissue_code,
            reissue_message=reissue_message,
            reissue_latency=reissue_latency,
            reissue_refund=reissue_refund,
            measurements=measurements,
            after=after,
            after_control=after_control,
            control_status=control_status,
            control_receipt=control_receipt,
            attempts=[abandoned, reissue],
        )

    def _attempt(
        self,
        target: Target,
        operation_id: str,
        *,
        jsonrpc_id: Any,
        status: str,
        client_visible_state: str,
        latency_ms: float,
        reason: str | None = None,
        receipt: dict[str, Any] | None = None,
        refund: dict[str, Any] | None = None,
    ) -> AttemptOutcome:
        """One call made by the SDK client, in the lab's attempt shape."""
        return AttemptOutcome(
            configuration=target.configuration.value,
            identity={
                "business_operation_id": operation_id,
                "idempotency_key": None,
                "jsonrpc_id": jsonrpc_id,
                "transport": self.endpoint,
                "client": "reference MCP SDK",
            },
            status=status,
            client_visible_state=client_visible_state,
            # The reference SDK hands back a parsed protocol result, not the
            # HTTP response; the wire record in extra has the HTTP status.
            http_status=None,
            latency_ms=latency_ms,
            reason=reason,
            refund=refund,
            receipt=receipt,
        )

    def _judge_and_report(self, target: Target, **seen: Any) -> ConfigurationResult:
        op: str = seen["op"]
        control_op: str = seen["control_op"]
        wire: UnkeyedMcpReissue.Wire = seen["wire"]
        prefix: str = seen["prefix"]
        baseline = seen["baseline"]
        at_reissue = seen["at_reissue"]
        after = seen["after"]
        after_control = seen["after_control"]
        measurements = seen["measurements"]

        def new_rows(
            snapshot: Any, earlier: Any, name: str, key: str
        ) -> list[dict[str, Any]]:
            known = {row[key] for row in getattr(earlier, name)}
            return [row for row in getattr(snapshot, name) if row[key] not in known]

        attempts_at = new_rows(at_reissue, baseline, "attempts", "attempt_id")
        attempts = new_rows(after, baseline, "attempts", "attempt_id")
        receipts = new_rows(after, baseline, "receipts", "receipt_id")
        records = new_rows(after, baseline, "idempotency_records", "record_id")
        permits = new_rows(after, baseline, "permits", "permit_id")
        debits = new_rows(after, baseline, "debits", "entry_id")
        refunds = new_rows(after, baseline, "refunds", "entry_id")
        control_records = new_rows(
            after_control, after, "idempotency_records", "record_id"
        )
        control_receipts = new_rows(after_control, after, "receipts", "receipt_id")

        crossings = target.injector.crossings(operation_id=op)
        effects = [e for e in target.ledger.effects() if e.operation_id == op]
        record_keys = [row["idempotency_key"] for row in records]
        derived = [key for key in record_keys if key.startswith(prefix)]
        record_key = derived[0] if len(derived) == 1 else None
        forwarded = {c.idempotency_key for c in crossings} | {
            e.idempotency_key for e in effects
        }

        first_code = seen["first_code"]
        early_answer = seen["early_answer"]
        refusal_code: int | None = None
        refusal_message: str | None = None
        if seen["first_answered"]:
            first_call = "answered"
        elif first_code is not None and first_code != self.sdk_read_timeout_code:
            first_call = "refused"
            refusal_code, refusal_message = first_code, seen["first_message"]
        elif early_answer and early_answer.get("error_code") is not None:
            first_call = "refused"
            refusal_code = early_answer["error_code"]
            refusal_message = early_answer["error_message"]
        else:
            first_call = "abandoned"

        reissue_receipt = seen["reissue_receipt"] or {}
        receipt_ids = [row["receipt_id"] for row in receipts]
        late_answer = seen["late_answer"]
        # The original's own attempt: the one dispatch in flight when the
        # re-issue was sent, read again after the run for its completion time.
        sent_at_reissue = [a for a in attempts_at if a["sent"]]
        original_id = (
            sent_at_reissue[0]["attempt_id"] if len(sent_at_reissue) == 1 else None
        )
        original_completed = next(
            (
                self._epoch(a.get("completed_at"))
                for a in attempts
                if a["attempt_id"] == original_id
            ),
            None,
        )
        lead_ms = (
            round((original_completed - seen["reissue_sent_at"]) * 1000, 1)
            if original_completed is not None
            else None
        )
        control_crossings = target.injector.dispatch_count(control_op)
        control_receipt = seen["control_receipt"] or {}
        control_keys = [row["idempotency_key"] for row in control_records]

        observed = self.Observed(
            tool_listed=seen["tool_listed"],
            keyed_calls=wire.keyed_calls(),
            call_ids=tuple(call["jsonrpc_id"] for call in wire.calls_for(op)),
            first_call=first_call,
            first_refusal_code=refusal_code,
            first_refusal_message=refusal_message,
            executions_at_reissue=seen["executions_at"],
            crossings_at_reissue=seen["crossings_at"],
            plan_applied=seen["applied_at"],
            sent_attempts_at_reissue=len(sent_at_reissue),
            receipts_at_reissue=at_reissue.receipt_count - baseline.receipt_count,
            reissue_lead_ms=lead_ms,
            delayed_crossings=sum(
                1
                for c in crossings
                if c.fault == FaultMode.DELAYED.value and c.delivered and c.reached_tool
            ),
            uncertain_outcome="delivery_uncertain"
            in [row["outcome"] for row in receipts],
            reissue_status=seen["reissue_status"],
            reissue_is_error=seen["reissue_is_error"],
            reissue_receipt_matches=len(receipt_ids) == 1
            and reissue_receipt.get("receipt_id") == receipt_ids[0],
            late_answer_seen=late_answer is not None,
            late_answer_matches=(
                late_answer.get("receipt_id") == reissue_receipt.get("receipt_id")
                if late_answer is not None
                else None
            ),
            executions=len(effects),
            crossings=len(crossings),
            reached_tool=sum(1 for c in crossings if c.reached_tool),
            sent_attempts=sum(1 for a in attempts if a["sent"]),
            debits=len(debits),
            refunds=len(refunds),
            receipt_outcomes=tuple(row["outcome"] for row in receipts),
            permits_minted=len(permits),
            receipt_permit_matches=len(receipts) == 1
            and receipts[0]["permit_id"] in {p["permit_id"] for p in permits},
            new_records=len(records),
            derived_records=len(derived),
            records_completed=bool(records)
            and all(row["completed"] for row in records),
            forwarded_key_matches_record=record_key is not None
            and forwarded == {record_key},
            control_executions=target.ledger.execution_count(control_op),
            control_crossings=control_crossings,
            control_success=seen["control_status"] == "success",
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
            abandon=seen["settings_view"]["client_abandon_after_seconds"],
        )
        risks = []
        if lead_ms is not None and 0 < lead_ms < self.narrow_lead_ms:
            risks.append(
                f"The re-issue was sent only {lead_ms:g} ms before the original "
                "completed, so it may have replayed a just-completed record "
                "rather than waited for the original."
            )
        if not observed.late_answer_seen:
            risks.append(
                "The abandoned request's own answer was not seen on the wire "
                "within the drain window, so only the re-issue's receipt was "
                "compared."
            )
        if observed.reissue_status == "in_progress":
            risks.append(
                "The gateway also documents idempotency_in_progress as a valid "
                "answer to a concurrent duplicate (docs/failure-semantics.md); "
                "this FAIL rests on its bounded wait for upstream calls, which "
                "the original fitted inside."
            )
        if verdict is Verdict.PASS:
            risks.append(
                "A real broken connection is not measured: under MCP 2026-07-28 "
                "closing the stream cancels the request, and a gateway that "
                "stops work there could leave the re-issue a cancelled, claimed "
                "attempt instead of a result to join."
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
            "abandoned_jsonrpc_id": ids[0] if ids else None,
            "reissue_jsonrpc_id": ids[1] if len(ids) > 1 else None,
            "jsonrpc_ids_differ": len(set(ids)) == len(ids) == 2,
            "client_idempotency_key_sent": observed.keyed_calls > 0,
            "abandoned_attempt": {
                "sdk_error_code": first_code,
                "latency_ms": round(seen["first_latency"], 1),
            },
            "abandoned_late_response": {
                "observed": late_answer is not None,
                "receipt_id": (late_answer or {}).get("receipt_id"),
                "outcome": (late_answer or {}).get("outcome"),
                "error_code": (late_answer or {}).get("error_code"),
            },
            "state_at_reissue": {
                "effect_ledger_executions": seen["executions_at"],
                "fault_layer_crossings": seen["crossings_at"],
                "fault_applied": seen["applied_at"],
                "gateway_attempt_states": [a["state"] for a in attempts_at],
                "gateway_new_receipts": observed.receipts_at_reissue,
            },
            "reissue_lead_ms": lead_ms,
            "reissue": {
                "status": seen["reissue_status"],
                "is_error": seen["reissue_is_error"],
                "receipt_id": reissue_receipt.get("receipt_id"),
                "receipt_outcome": reissue_receipt.get("outcome"),
                "latency_ms": round(seen["reissue_latency"], 1),
                "jsonrpc_code": seen["reissue_code"],
                "reason": seen["reissue_message"],
                "forwarded_idempotency_key": (seen["reissue_refund"] or {}).get(
                    "forwarded_idempotency_key"
                ),
            },
            "derived_key_prefix_observed": record_key[: len(prefix)]
            if record_key
            else None,
            "governed_idempotency_record_key": record_key,
            "forwarded_keys_seen_downstream": sorted(k for k in forwarded if k),
            "forwarded_key_matches_record": observed.forwarded_key_matches_record,
            "auto_permit_ids": [p["permit_id"] for p in permits],
            "receipt_permit_id": receipts[0]["permit_id"]
            if len(receipts) == 1
            else None,
            "same_receipt_for_both_ids": observed.reissue_receipt_matches
            and observed.late_answer_matches is not False,
            "effect_ledger_execution_count": observed.executions,
            "fault_layer_downstream_requests": observed.crossings,
            "fault_layer_requests_reaching_tool": observed.reached_tool,
            "gateway_sent_attempts": observed.sent_attempts,
            "gateway_debits": observed.debits,
            "gateway_refunds": observed.refunds,
            "gateway_receipts": len(receipts),
            "receipt_outcomes": list(observed.receipt_outcomes),
            "dispatch_attempt_states": [a["state"] for a in attempts],
            "distinct_arguments_control": {
                "operation_id": control_op,
                "status": seen["control_status"],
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
            f"T21 {target.configuration.value}: {verdict.value}",
            scenario=self.test_id,
            configuration=target.configuration.value,
            verdict=verdict.value,
        )
        return self.result(
            target,
            verdict=verdict,
            observation=observation,
            measurements=measurements,
            attempts=seen["attempts"],
            remaining_risks=risks,
            extra=extra,
        )

    @staticmethod
    def _observation(
        o: UnkeyedMcpReissue.Observed,
        *,
        verdict: Verdict,
        premise_errors: list[str],
        failures: list[str],
        ids: list[Any],
        prefix: str,
        protocol_version: str,
        abandon: float,
    ) -> str:
        if premise_errors:
            return (
                "This run did not measure the scenario. Premise not met: "
                + "; ".join(premise_errors)
                + "."
            )
        first_id = ids[0] if ids else "?"
        second_id = ids[1] if len(ids) > 1 else "?"
        if o.first_call == "refused":
            return (
                "The reference MCP SDK client (protocol "
                f"{protocol_version}) sent an unkeyed tools/call and the gateway "
                f"refused it ({o.first_refusal_code} {o.first_refusal_message}). "
                "Guarantee not met: " + "; ".join(failures) + "."
            )
        text = (
            f"The reference MCP SDK client (protocol {protocol_version}) sent an "
            f"unkeyed tools/call with JSON-RPC id {first_id} and stopped waiting "
            f"after {abandon:g} s without cancelling it. The tool had executed "
            "and its answer was still held (effect ledger 1, fault layer "
            "crossings 0). The client sent the same call again with JSON-RPC id "
            f"{second_id}, again with no key. "
        )
        if verdict is Verdict.PASS:
            late = (
                " The abandoned request's own late answer carried the same receipt."
                if o.late_answer_seen
                else ""
            )
            return (
                text + "The gateway resolved both to one derived key "
                f"({prefix}...) and one auto permit, dispatched once and charged "
                "once, and returned the original success receipt to the "
                f"re-issue.{late} Independent instruments: the effect ledger "
                f"recorded {o.executions} execution(s) and the fault layer "
                f"{o.crossings} request(s) into the tool. Gateway-reported: "
                f"{o.debits} debit(s) and {len(o.receipt_outcomes)} receipt(s). "
                "A control with different arguments executed once under its own "
                "derived key, so the join is scoped to the call, not to every "
                "unkeyed call."
            )
        return text + "Guarantee not met: " + "; ".join(failures) + "."
