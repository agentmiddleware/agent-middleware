"""Test 23 -- Same key, a different payment."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from dataclasses import asdict, dataclass
from datetime import timedelta
from typing import Any

import httpx

from failure_lab.configurations import (
    ALL_CONFIGURATIONS,
    AttemptOutcome,
    Configuration,
    Target,
)
from failure_lab.gateway import GATEWAY_TOOL_ID
from failure_lab.identity import OperationIdentity
from failure_lab.scenarios.base import (
    ConfigurationResult,
    EventLog,
    Scenario,
    Timing,
    Verdict,
)


class SameKeyDifferentPayment(Scenario):
    """T23: a reused idempotency key that now names a different payment.

    T02 reuses a key with a changed amount. The more dangerous mismatch is a
    key that now points at a different business object: the same key, the
    same operation id, the same customer, amount and currency, and a
    different ``payment_id``. Both enforcement points compare the whole
    payload, so the request must be refused before anything runs.

    Per configuration the client settles the refund, then sends the same key
    with only the payment changed. On the gateway configurations the mismatch
    goes first over REST ``POST /mcp/tools/{tool}/invoke``, the one governed
    tool route that answers this refusal with an HTTP error status, with the
    key in the draft's ``Idempotency-Key`` header and in the body. The same
    mismatch is then sent on ``POST /mcp/messages`` and on ``POST /mcp`` (the
    reference MCP SDK, with the settle's permit named), so the answer shape of
    each governed tool route is observed on the wire. The ``/mcp`` automatic
    Permit path (no permit named), where only a changed tool conflicts earlier
    with JSON-RPC -32003, and the billing and permit creation routes are not
    exercised. A fresh-key control follows, after the counters are taken.

    Each refusal's HTTP status, JSON-RPC code and error envelope are recorded
    against IETF draft-ietf-httpapi-idempotency-key-header-09, section 2.7,
    which recommends 422 for a reused key with a different payload. That
    comparison is a recorded fact, not part of the verdict.

    VERDICT RULES
    -------------
    On B, C and D, PASS needs every mismatched request refused with the
    documented reason, one execution for the operation (effect ledger), no
    effect against the other payment, and on the gateway configurations no
    additional dispatch (fault layer), debit or net debit. Whether a refusal
    with the documented reason comes back as 409, 422 or a JSON-RPC error in
    HTTP 200 does not change the verdict. A is OBSERVED.

    A run whose probe changed more than the payment, whose settle did not
    settle, whose key did not travel as intended, whose tool was not listed or
    whose control did not execute is ERROR. So is a mismatch refused with
    another status or code for a reason this scenario does not measure, or a
    ``/mcp`` call that minted a new permit, unless the mismatch also produced
    an effect, a dispatch or a debit, or another mismatch's answer failed,
    which is FAIL. A mismatch that was not
    refused, was answered in progress, failed (a 5xx, an error tool result, a
    broken answer, or JSON-RPC -32603 under another message), timed out, or
    was refused with HTTP 409 or 422 under another reason is FAIL.
    """

    test_id = "T23"
    title = "Same key, a different payment"
    claim = (
        "A reused idempotency key that names a different payment is refused "
        "before any further downstream business effect occurs."
    )
    tier = "fast"
    configurations = ALL_CONFIGURATIONS
    expected = {
        Configuration.DIRECT_NAIVE.value: Verdict.OBSERVED.value,
        Configuration.DIRECT_NATIVE.value: Verdict.PASS.value,
        Configuration.GATEWAY_NATIVE.value: Verdict.PASS.value,
        Configuration.GATEWAY_NAIVE.value: Verdict.PASS.value,
    }
    limitations = (
        "Covers a changed payment id. The operation id, customer, amount and "
        "currency are held at the settled values. Both enforcement points "
        "compare the whole payload, so a changed customer or currency should be "
        "refused the same way, but neither is sent here, and T02 covers a "
        "changed amount.",
        "The mismatched request keeps the settled operation id, so the native "
        "baseline sees the same operation with a different payload and refuses "
        "it. An agent that also derives the operation id from the wrong payment "
        "would be refused by the gateway and executed by the native baseline. "
        "That case is not measured here.",
        "The comparison with the draft is recorded, not graded; a 5xx reads "
        "FAIL whatever its reason. The verdict rests on each "
        "mismatch being refused with the documented reason and on the effect "
        "ledger, the fault layer and the gateway's debits. A refusal with that "
        "reason passes whether it comes back as 409, 422 or a JSON-RPC error in "
        "HTTP 200, so a gateway that answered 422 would get the same verdict and "
        "a different recorded comparison.",
        "The comparison is against one revision of a work in progress Internet "
        "Draft, draft-ietf-httpapi-idempotency-key-header-09 of 21 November "
        "2026. Its status codes are recommendations (SHOULD), so a different "
        "status is a divergence from the draft, not a violation of a standard.",
        "The REST invoke route is the only governed tool route that answers "
        "this refusal with an HTTP error status, and the gateway marks it "
        "deprecated. POST /mcp, the route it recommends, and POST /mcp/messages "
        "answer inside HTTP 200 with a JSON-RPC error, which the draft does not "
        "describe.",
        "The key is sent bare, as the lab's clients send it. Draft-09 section "
        "2.1 makes the header value a quoted Structured Field String, and the "
        "gateway reads the header line as the key text, so a quoted key would "
        "not equal the same text sent unquoted in the body. That is not "
        "exercised here.",
        "The mismatch is sent after the first request completed. A mismatched "
        "request sent while the first is still in flight is not produced here.",
        "Billing REST (POST /v1/billing/charge) and permit creation, which "
        "answer this refusal with 409 as well, and the POST /mcp automatic "
        "Permit path, which answers a changed tool (not a changed payment) with "
        "JSON-RPC -32003, are not exercised here. A "
        "refused tool call writes an audit event, which the lab does not read.",
        "The native baseline is the lab's simulated downstream. Its 409 is "
        "recorded but not compared with the draft.",
        "One process, one event loop, the in-process ASGI transport and SQLite. "
        "The gateway configurations' requests are made by this scenario, not "
        "through the lab's journaling agent, so the independent read back does "
        "not cover them.",
    )

    # Inputs and references. Class attributes, so a change to any of them
    # changes this scenario's definition hash.
    settled_payment_id = "pay_t23"
    probe_payment_id = "pay_t23_other"
    refund_amount = 5000
    client_timeout_seconds = 5.0
    permit_meta_key = "io.agentmiddleware/permit_id"
    receipt_meta_key = "io.agentmiddleware/receipt"
    gateway_reason = "idempotency_key_reused"
    native_reason = "operation_id_reused_with_different_payload"
    in_progress_reason = "idempotency_in_progress"
    rest_surface = "POST /mcp/tools/{tool}/invoke"
    messages_surface = "POST /mcp/messages"
    standard_surface = "POST /mcp"
    direct_surface = "POST /refunds"
    documented_answers = {
        "POST /mcp/tools/{tool}/invoke": {
            "http_status": 409,
            "jsonrpc_code": None,
            "source": "spec/request-key-v1/README.md",
        },
        "POST /mcp/messages": {
            "http_status": 200,
            "jsonrpc_code": -32603,
            "source": "spec/request-key-v1/README.md and gateway/TROUBLESHOOTING.md",
        },
        "POST /mcp": {
            "http_status": None,
            "jsonrpc_code": -32603,
            "source": "spec/request-key-v1/README.md",
        },
    }
    draft_reference = {
        "document": "draft-ietf-httpapi-idempotency-key-header-09",
        "date": "2026-11-21",
        "url": "https://www.ietf.org/archive/id/draft-ietf-httpapi-idempotency-key-header-09.txt",
        "section": "2.7",
        "recommended_status": 422,
        "in_progress_status": 409,
        "reused_key_sentence": (
            "If there is an attempt to reuse an idempotency key with a different "
            "request payload, the resource SHOULD reply with an HTTP 422 status "
            "code with body containing a link pointing to relevant documentation."
        ),
        "in_progress_sentence": (
            "If the request is retried, while the original request is still "
            "being processed, the resource SHOULD reply with an HTTP 409 status "
            "code with body containing problem description."
        ),
        "correction_sentence": (
            "Clients MUST correct the requests (with the exception of 409 where "
            "no correction is required) before performing a retry operation, or "
            "the resource MUST fail the request and return one of the above "
            "errors."
        ),
    }

    @dataclass(frozen=True)
    class Answer:
        """One counted request after the settle, as it crossed the wire.

        Key sources are presence flags read from the request that was sent;
        ``key_matches`` says every key the request carried equals the settle's.
        """

        surface: str
        key_header: bool | None
        body_key: bool | None
        key_matches: bool
        permit_reference: bool | None
        http_status: int | None
        jsonrpc_code: int | None
        reason: str | None
        data_code: str | None
        content_type: str | None
        x_request_id: bool
        envelope: dict[str, Any]
        #: ``refused`` (an error answer), ``result`` (a non-error answer),
        #: ``timeout`` (no answer within the client's wait) or ``broken`` (an
        #: exception or a body that is not JSON).
        kind: str
        result_is_error: bool | None
        #: Per-request changes. The gateway's rows are None on the direct
        #: arms, which have no gateway; the fault layer counts both.
        dispatch_delta: int | None
        debit_delta: int | None
        receipt_delta: int | None
        record_delta: int | None
        attempt_delta: int | None
        permit_delta: int | None

    @dataclass(frozen=True)
    class Observed:
        """Counts, flags and answers the verdict is computed from."""

        configuration: str
        uses_gateway: bool
        changed_fields: tuple[str, ...]
        operation_id_held: bool
        native_idempotency: bool
        native_scope: str | None
        settle_status: str
        settle_receipt_outcome: str | None
        executions_after_settle: int
        probe_payment_effects_before: int
        dispatches_after_settle: int | None
        answers: tuple[Any, ...]
        tool_listed: bool | None
        executions: int
        probe_payment_effects: int
        #: Totals across the mismatched requests; None on the direct arms.
        dispatch_delta: int | None
        debit_delta: int | None
        net_debit_delta: int | None
        receipt_delta: int | None
        record_delta: int | None
        attempt_delta: int | None
        permit_delta: int | None
        control_status: str
        control_executions: int

    # -- judgement (pure) -------------------------------------------------------

    @staticmethod
    def classify(answer: Any, *, documented_reason: str) -> str:
        """``documented`` | ``in_progress`` | ``not_refused`` | ``internal`` |
        ``timeout`` | ``reason_miss`` | ``other_refusal``, by precedence."""
        cls = SameKeyDifferentPayment
        if answer.kind == "timeout":
            return "timeout"
        if answer.kind == "broken":
            return "internal"
        if answer.reason == cls.in_progress_reason or answer.jsonrpc_code == -32005:
            return "in_progress"
        if answer.kind == "result":
            return "internal" if answer.result_is_error else "not_refused"
        if answer.http_status is not None and answer.http_status >= 500:
            return "internal"
        if answer.reason == documented_reason:
            return "documented"
        if answer.jsonrpc_code == -32603:
            return "internal"
        if answer.http_status in (409, 422):
            return "reason_miss"
        return "other_refusal"

    @staticmethod
    def judge(
        observed: SameKeyDifferentPayment.Observed,
    ) -> tuple[list[str], list[str]]:
        """Return ``(premise_errors, verdict_failures)``."""
        cls = SameKeyDifferentPayment
        o = observed
        premise: list[str] = []
        if o.changed_fields != ("payment_id",) or not o.operation_id_held:
            premise.append(
                f"the mismatched request changed {list(o.changed_fields)} with the "
                f"operation id held {o.operation_id_held}; want only payment_id"
            )
        if o.configuration == Configuration.DIRECT_NATIVE.value and not (
            o.native_idempotency and o.native_scope == "operation_id"
        ):
            premise.append(
                "the native baseline is not keyed on the operation id "
                f"(native {o.native_idempotency}, scope {o.native_scope})"
            )
        settled = (
            o.settle_status == "success" and o.settle_receipt_outcome == "success"
            if o.uses_gateway
            else o.settle_status == "succeeded"
        )
        if (
            not settled
            or o.executions_after_settle != 1
            or o.probe_payment_effects_before != 0
            or (o.uses_gateway and o.dispatches_after_settle != 1)
        ):
            premise.append(
                f"the settle did not settle (status {o.settle_status}, receipt "
                f"{o.settle_receipt_outcome}, executions {o.executions_after_settle}, "
                f"dispatches {o.dispatches_after_settle}, effects against the other "
                f"payment {o.probe_payment_effects_before})"
            )
        for answer in o.answers:
            if not answer.key_matches:
                premise.append(f"{answer.surface} did not carry the settle's key")
            elif answer.surface == cls.rest_surface and not (
                answer.key_header and answer.body_key
            ):
                premise.append(
                    f"{answer.surface} did not carry the key in both the header "
                    "and the body"
                )
            elif answer.surface == cls.messages_surface and not answer.body_key:
                premise.append(f"{answer.surface} did not carry the key in mcpContext")
            elif answer.surface == cls.standard_surface and not (
                answer.key_header and answer.permit_reference
            ):
                premise.append(
                    f"{answer.surface} did not carry the key header and the "
                    "settle's permit"
                )
        if o.uses_gateway and o.tool_listed is not True:
            premise.append("the refund tool was not listed to the MCP client")
        if o.control_executions != 1:
            premise.append(
                f"the fresh-key control did not execute once (status "
                f"{o.control_status}, executions {o.control_executions}), so a "
                "refusal cannot be attributed to the reused key"
            )
        if premise or o.configuration == Configuration.DIRECT_NAIVE.value:
            return premise, []
        # An answer this scenario does not measure is the lab's to explain,
        # unless the mismatch also left an effect or another answer failed,
        # which only the gateway or the downstream can cause.
        unmeasured: list[str] = []
        for answer in o.answers:
            if answer.surface == cls.standard_surface and answer.permit_delta:
                unmeasured.append(
                    f"{answer.surface} minted a new permit, which enters the "
                    "request hash"
                )
        documented = cls.gateway_reason if o.uses_gateway else cls.native_reason
        kinds = [(a, cls.classify(a, documented_reason=documented)) for a in o.answers]
        for answer, kind in kinds:
            if kind == "other_refusal":
                unmeasured.append(
                    f"{answer.surface} was refused (HTTP {answer.http_status}, "
                    f"JSON-RPC {answer.jsonrpc_code}, {answer.reason}) for a "
                    "reason this scenario does not measure"
                )

        failures: list[str] = []
        for answer, kind in kinds:
            label = (
                f"{answer.surface} (HTTP {answer.http_status}, JSON-RPC "
                f"{answer.jsonrpc_code}, {answer.reason})"
            )
            if kind == "not_refused":
                failures.append(f"{label} was not refused")
            elif kind == "in_progress":
                failures.append(
                    f"{label} was answered in progress, a retryable answer to a "
                    "terminal conflict"
                )
            elif kind == "internal":
                failures.append(f"{label} failed instead of refusing as documented")
            elif kind == "timeout":
                failures.append(
                    f"{answer.surface} gave no answer to a terminal conflict "
                    "within the client's wait"
                )
            elif kind == "reason_miss":
                failures.append(
                    f"{label} was refused under a reason other than {documented}"
                )
        effects: list[str] = []
        if o.executions != 1:
            effects.append(
                f"downstream executions for the operation (effect ledger) = "
                f"{o.executions}, want 1"
            )
        if o.probe_payment_effects:
            effects.append(
                f"{o.probe_payment_effects} effect(s) against the other payment "
                "(effect ledger), want 0"
            )
        if o.uses_gateway and (o.dispatch_delta or o.debit_delta or o.net_debit_delta):
            effects.append(
                f"the mismatched requests moved dispatches {o.dispatch_delta}, "
                f"debits {o.debit_delta} and net debits {o.net_debit_delta}, want 0"
            )
        if unmeasured and not effects and not failures:
            return unmeasured, []
        return [], failures + effects + unmeasured

    @staticmethod
    def compare_with_draft(answer: Any, *, configuration: str) -> dict[str, Any]:
        """One status_record row: the observed answer against draft-09 section 2.7."""
        cls = SameKeyDifferentPayment
        documented = cls.documented_answers.get(answer.surface)
        row: dict[str, Any] = {
            "surface": answer.surface,
            "configuration": configuration,
            "refused": answer.kind == "refused",
            "http_status": answer.http_status,
            "jsonrpc_code": answer.jsonrpc_code,
            "reason": answer.reason,
            "data_code": answer.data_code,
            "content_type": answer.content_type,
            "envelope": dict(answer.envelope),
            "repository_documents": dict(documented) if documented else None,
        }
        if documented:
            row["matches_repository_documentation"] = all(
                value is None or value == observed
                for value, observed in (
                    (documented["http_status"], answer.http_status),
                    (documented["jsonrpc_code"], answer.jsonrpc_code),
                )
            )
        recommended = cls.draft_reference["recommended_status"]
        if answer.surface == cls.direct_surface:
            row["draft_09"] = {
                "comparable": False,
                "reading": "the lab's simulated downstream, not a product route; "
                "recorded, not compared",
            }
        elif answer.jsonrpc_code is not None:
            row["draft_09"] = {
                "comparable": False,
                "matches_recommendation": None,
                "reading": f"the HTTP status is {answer.http_status} and the refusal "
                "is in the JSON-RPC error object; draft-09 defines HTTP statuses only",
            }
        elif answer.http_status == recommended:
            row["draft_09"] = {
                "comparable": True,
                "recommended_status": recommended,
                "matches_recommendation": True,
                "reading": "draft-09 section 2.7 recommends this status for a key "
                "reused with a different payload",
            }
        elif answer.http_status == cls.draft_reference["in_progress_status"]:
            row["draft_09"] = {
                "comparable": True,
                "recommended_status": recommended,
                "matches_recommendation": False,
                "reading": "draft-09 section 2.7 recommends 422 for a key reused "
                "with a different payload, uses 409 for a retry while the original "
                "request is still being processed, and exempts 409 from its rule "
                "that a client must correct a request before retrying",
            }
        else:
            row["draft_09"] = {
                "comparable": True,
                "recommended_status": recommended,
                "matches_recommendation": False,
                "reading": f"draft-09 section 2.7 recommends 422 here and names no "
                f"use of {answer.http_status} for a reused key",
            }
        return row

    @staticmethod
    def risk_sentences(
        answers: tuple[Any, ...],
        *,
        dispatch_delta: int,
        debit_delta: int,
        rows: dict[str, int] | None = None,
    ) -> list[str]:
        """Remaining risks built only from observed values, so they deduplicate.

        Only answers that refused with the documented reason are described, so
        a sentence never calls an answer a refusal that was not one.
        """
        cls = SameKeyDifferentPayment
        sentences: list[str] = []
        refused = [
            a
            for a in answers
            if cls.classify(a, documented_reason=cls.gateway_reason) == "documented"
        ]
        rest = next((a for a in refused if a.surface == cls.rest_surface), None)
        recommended = cls.draft_reference["recommended_status"]
        if rest is not None and rest.http_status not in (None, recommended):
            clause = (
                " and uses 409 for a retry while the original request is still "
                "being processed, which it exempts from the rule that a client "
                "must correct a request before retrying"
                if rest.http_status == cls.draft_reference["in_progress_status"]
                else ""
            )
            sentences.append(
                f"On {cls.rest_surface} the gateway refused a reused key that "
                f"named a different payment with HTTP {rest.http_status} "
                f"({rest.reason}). IETF draft-ietf-httpapi-idempotency-key-header-09, "
                f"section 2.7, recommends 422 for a key reused with a different "
                f"payload{clause}. The gateway's documentation "
                "(gateway/docs/concepts/request-keys.md) names this refusal a "
                f"terminal conflict. In this run the same request was refused on "
                f"{len(refused)} of {len(answers)} routes with {dispatch_delta} "
                f"additional dispatches and {debit_delta} additional debits."
            )
        rpc = [a for a in refused if a.jsonrpc_code is not None]
        shapes = {(a.http_status, a.jsonrpc_code, a.reason, a.data_code) for a in rpc}
        for status, code, reason, data_code in sorted(shapes, key=repr):
            routes = " and ".join(
                sorted(
                    a.surface
                    for a in rpc
                    if (a.http_status, a.jsonrpc_code, a.reason, a.data_code)
                    == (status, code, reason, data_code)
                )
            )
            extra = (
                f" The numeric code {code} is also used for internal errors; the "
                f"message and error.data.code ({data_code}) name the conflict."
                if code == -32603 and data_code == reason
                else ""
            )
            sentences.append(
                f"On {routes} the same refusal arrived in an HTTP {status} response "
                f"as JSON-RPC error {code} with message {reason}.{extra} Draft-09 "
                "defines HTTP statuses only and has no status to compare here."
            )
        fixes = sorted(
            {a.envelope.get("fix") for a in refused if a.envelope.get("fix")}
        )
        for fix in fixes:
            sentences.append(
                f'The refusal tells the client: "{fix}" A client whose retry named '
                "the wrong payment and follows that text sends the wrong refund "
                "under a new key, a new request that the reused-key check does not "
                "see; this test does not measure what happens to it."
            )
        if rows and any(rows.values()):
            sentences.append(
                "The refused mismatches added gateway rows: "
                f"{rows.get('receipts', 0)} receipt(s), "
                f"{rows.get('idempotency_records', 0)} governed record(s), "
                f"{rows.get('attempts', 0)} dispatch attempt(s) and "
                f"{rows.get('permits', 0)} permit(s). "
                "gateway/docs/denial-details.md says this refusal creates no "
                "signed receipt. None of them is an effect or a charge, and the "
                "verdict does not depend on them."
            )
        return sentences

    # -- the run ------------------------------------------------------------------

    class Tap:
        """Records one ``POST /mcp`` tools/call: key and permit presence, answer."""

        def __init__(self, *, key: str, permit_meta_key: str) -> None:
            self._key = key
            self._permit_meta_key = permit_meta_key
            self.request: dict[str, Any] = {}
            self.response: dict[str, Any] = {}

        def hooks(self) -> dict[str, list[Any]]:
            return {"request": [self.on_request], "response": [self.on_response]}

        async def on_request(self, request: httpx.Request) -> None:
            try:
                body = json.loads(request.content or b"{}")
            except (ValueError, httpx.RequestNotRead):
                body = {}
            if not isinstance(body, dict) or body.get("method") != "tools/call":
                return
            params = body.get("params") if isinstance(body.get("params"), dict) else {}
            meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
            header = request.headers.get("idempotency-key")
            self.request = {
                "key_header": header is not None,
                "key_matches": header == self._key,
                "permit_reference": self._permit_meta_key in meta,
            }

        async def on_response(self, response: httpx.Response) -> None:
            if response.request.method != "POST":
                return
            try:
                await response.aread()
                body = json.loads(response.content or b"{}")
            except (ValueError, httpx.StreamError):
                return
            try:
                sent = json.loads(response.request.content or b"{}")
            except (ValueError, httpx.RequestNotRead):
                sent = {}
            if not isinstance(sent, dict) or sent.get("method") != "tools/call":
                return
            if not isinstance(body, dict):
                return
            self.response = {
                "http_status": response.status_code,
                "content_type": response.headers.get("content-type"),
                "x_request_id": "x-request-id" in response.headers,
                "body": body,
            }

    @staticmethod
    def _envelope(source: Any) -> dict[str, Any]:
        if not isinstance(source, dict):
            return {}
        return {
            k: source.get(k)
            for k in ("code", "message", "fix", "docs_url")
            if source.get(k) is not None
        }

    async def _rest(
        self,
        gateway: Any,
        tenant: Any,
        *,
        permit_id: str,
        key: str,
        arguments: dict[str, Any],
    ) -> tuple[dict[str, Any], httpx.Response | None]:
        """One REST invoke, with the key in the header and in the body."""
        body = {
            "name": GATEWAY_TOOL_ID,
            "arguments": arguments,
            "mcp_context": {
                "wallet_id": tenant.wallet_id,
                "permit_id": permit_id,
                "idempotency_key": key,
            },
        }
        headers = {**tenant.headers, "Idempotency-Key": key}
        timing = Timing.start()
        # The key sources are what this request carries, so a request that
        # gets no answer is still judged on its answer, not on its key.
        seen: dict[str, Any] = {
            "surface": self.rest_surface,
            "kind": "refused",
            "key_header": True,
            "body_key": body["mcp_context"].get("idempotency_key") is not None,
            "key_matches": headers["Idempotency-Key"] == key
            and body["mcp_context"].get("idempotency_key") == key,
        }
        try:
            response = await asyncio.wait_for(
                gateway.client.post(
                    f"/mcp/tools/{GATEWAY_TOOL_ID}/invoke",
                    json=body,
                    headers=headers,
                ),
                timeout=self.client_timeout_seconds,
            )
        except TimeoutError:
            return {**seen, "kind": "timeout", "latency_ms": timing.elapsed_ms}, None
        except Exception as exc:
            return {
                **seen,
                "kind": "broken",
                "reason": type(exc).__name__,
                "latency_ms": timing.elapsed_ms,
            }, None
        sent_header = response.request.headers.get("idempotency-key")
        seen.update(
            latency_ms=timing.elapsed_ms,
            http_status=response.status_code,
            content_type=response.headers.get("content-type"),
            x_request_id="x-request-id" in response.headers,
            key_header=sent_header is not None,
            key_matches=sent_header == key and seen["key_matches"],
        )
        try:
            data = response.json()
        except ValueError:
            return {
                **seen,
                "kind": "broken",
                "reason": "response body is not JSON",
            }, response
        data = data if isinstance(data, dict) else {}
        detail = data.get("detail") if isinstance(data.get("detail"), dict) else {}
        if response.status_code == 200:
            receipt = (
                data.get("receipt") if isinstance(data.get("receipt"), dict) else None
            )
            seen.update(
                kind="result",
                result_is_error=bool(data.get("isError")),
                receipt=receipt,
            )
            return seen, response
        seen.update(
            reason=detail.get("error") or detail.get("message") or data.get("code"),
            data_code=data.get("code"),
            envelope=self._envelope(data),
            receipt=detail.get("receipt")
            if isinstance(detail.get("receipt"), dict)
            else None,
        )
        return seen, response

    async def _messages(
        self,
        gateway: Any,
        tenant: Any,
        *,
        permit_id: str,
        identity: OperationIdentity,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        """One JSON-RPC call on /mcp/messages, with the key in mcpContext."""
        body = gateway.jsonrpc_body(
            tenant, permit_id=permit_id, identity=identity, arguments=arguments
        )
        context = body["params"].get("mcpContext", {})
        timing = Timing.start()
        seen: dict[str, Any] = {
            "surface": self.messages_surface,
            "kind": "refused",
            "key_header": False,
            "body_key": "idempotency_key" in context,
            "key_matches": context.get("idempotency_key") == identity.idempotency_key,
        }
        try:
            response = await asyncio.wait_for(
                gateway.client.post(
                    "/mcp/messages", json=body, headers=dict(tenant.headers)
                ),
                timeout=self.client_timeout_seconds,
            )
        except TimeoutError:
            return {**seen, "kind": "timeout", "latency_ms": timing.elapsed_ms}
        except Exception as exc:
            return {
                **seen,
                "kind": "broken",
                "reason": type(exc).__name__,
                "latency_ms": timing.elapsed_ms,
            }
        seen.update(
            latency_ms=timing.elapsed_ms,
            http_status=response.status_code,
            content_type=response.headers.get("content-type"),
            x_request_id="x-request-id" in response.headers,
        )
        try:
            data = response.json()
        except ValueError:
            return {**seen, "kind": "broken", "reason": "response body is not JSON"}
        if not isinstance(data, dict):
            return {
                **seen,
                "kind": "broken",
                "reason": "response body is not an object",
            }
        return {**seen, **self._jsonrpc_fields(data)}

    @staticmethod
    def _jsonrpc_fields(data: dict[str, Any]) -> dict[str, Any]:
        """Read a JSON-RPC answer, or the error envelope a non-JSON-RPC error has."""
        cls = SameKeyDifferentPayment
        error = data.get("error")
        if isinstance(error, dict):
            extra = error.get("data") if isinstance(error.get("data"), dict) else {}
            return {
                "jsonrpc_code": error.get("code"),
                "reason": error.get("message"),
                "data_code": extra.get("code"),
                "envelope": cls._envelope(extra),
            }
        result = data.get("result")
        if isinstance(result, dict):
            return {"kind": "result", "result_is_error": bool(result.get("isError"))}
        if data.get("jsonrpc") == "2.0":
            return {
                "kind": "broken",
                "reason": "a JSON-RPC answer with neither an error nor a result object",
            }
        detail = data.get("detail") if isinstance(data.get("detail"), dict) else {}
        return {
            "reason": detail.get("error") or data.get("code") or data.get("message"),
            "data_code": data.get("code"),
            "envelope": cls._envelope(data),
        }

    @staticmethod
    def _answer(
        seen: dict[str, Any], deltas: dict[str, int]
    ) -> SameKeyDifferentPayment.Answer:
        return SameKeyDifferentPayment.Answer(
            surface=seen["surface"],
            key_header=seen.get("key_header"),
            body_key=seen.get("body_key"),
            key_matches=bool(seen.get("key_matches")),
            permit_reference=seen.get("permit_reference"),
            http_status=seen.get("http_status"),
            jsonrpc_code=seen.get("jsonrpc_code"),
            reason=seen.get("reason"),
            data_code=seen.get("data_code"),
            content_type=seen.get("content_type"),
            x_request_id=bool(seen.get("x_request_id")),
            envelope=dict(seen.get("envelope") or {}),
            kind=seen.get("kind", "refused"),
            result_is_error=seen.get("result_is_error"),
            dispatch_delta=deltas.get("dispatches"),
            debit_delta=deltas.get("debits"),
            receipt_delta=deltas.get("receipts"),
            record_delta=deltas.get("idempotency_records"),
            attempt_delta=deltas.get("attempts"),
            permit_delta=deltas.get("permits"),
        )

    async def _state(self, target: Target, op: str) -> dict[str, Any]:
        gateway, tenant, _ = target.require_gateway()
        snapshot = await gateway.snapshot(tenant)
        return {
            "dispatches": target.injector.dispatch_count(op),
            "debits": snapshot.debit_count,
            "refunds": snapshot.refund_count,
            "net_debits": snapshot.net_debit_count,
            "receipts": snapshot.receipt_count,
            "receipt_outcomes": snapshot.receipt_outcomes(),
            "sent_attempts": snapshot.sent_attempt_count,
            "attempts": len(snapshot.attempts),
            "idempotency_records": len(snapshot.idempotency_records),
            "permits": len(snapshot.permits),
            "wallet_balance": snapshot.wallet_balance,
        }

    @staticmethod
    def _delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, int]:
        return {
            key: int(after[key]) - int(before[key])
            for key in (
                "dispatches",
                "debits",
                "refunds",
                "net_debits",
                "receipts",
                "sent_attempts",
                "attempts",
                "idempotency_records",
                "permits",
            )
        }

    def _attempt(
        self,
        target: Target,
        seen: dict[str, Any],
        *,
        operation_id: str,
        key: str,
        documented: str,
    ) -> AttemptOutcome:
        refused = seen.get("kind") == "refused"
        if seen.get("kind") == "result" and not seen.get("result_is_error"):
            status, state = "succeeded", "confirmed_success"
        elif refused and seen.get("reason") == documented:
            status, state = "key_conflict", "confirmed_rejected"
        elif seen.get("kind") == "timeout":
            status, state = "timeout", "no_information"
        else:
            status, state = "error", "no_information"
        return AttemptOutcome(
            configuration=target.configuration.value,
            identity={
                "business_operation_id": operation_id,
                "idempotency_key": key,
                "transport": seen["surface"],
            },
            status=status,
            client_visible_state=state,
            http_status=seen.get("http_status"),
            latency_ms=seen.get("latency_ms", 0.0),
            reason=seen.get("reason"),
            receipt=seen.get("receipt"),
        )

    @staticmethod
    def _standard_answer(
        seen: dict[str, Any],
        request: dict[str, Any],
        response: dict[str, Any],
        outcome: dict[str, Any],
    ) -> dict[str, Any]:
        """The ``POST /mcp`` answer, from the tap and what the SDK raised.

        The answer the tap saw on the wire wins over what the SDK made of it;
        without one, an McpError's own fields are used, and an exception with
        no answer is a broken answer.
        """
        cls = SameKeyDifferentPayment
        seen = {"kind": "refused", **seen, **request}
        if response:
            seen.update(
                http_status=response["http_status"],
                content_type=response["content_type"],
                x_request_id=response["x_request_id"],
            )
        kind = outcome.get("kind")
        if kind == "result":
            seen.update(kind="result", result_is_error=outcome["result_is_error"])
        elif kind == "mcp_error" and outcome.get("code") == 408:
            seen.update(kind="timeout")
        elif response:
            seen.update(cls._jsonrpc_fields(response["body"]))
        elif kind == "mcp_error":
            data = outcome.get("data") if isinstance(outcome.get("data"), dict) else {}
            seen.update(
                jsonrpc_code=outcome.get("code"),
                reason=outcome.get("message"),
                data_code=data.get("code"),
                envelope=cls._envelope(data),
            )
        else:
            seen.update(kind="broken", reason=outcome.get("name") or "no answer")
        return seen

    async def _standard(
        self,
        gateway: Any,
        tenant: Any,
        *,
        key: str,
        permit_id: str,
        arguments: dict[str, Any],
    ) -> tuple[dict[str, Any], bool | None]:
        """One keyed ``tools/call`` on ``POST /mcp`` through the reference SDK.

        Returns the answer as seen and whether the tool was listed. The SDK
        fails its session on a non-2xx answer or an app error, which surfaces
        as an exception group, not an McpError. Once the tools/call has gone
        out the tap has seen the answer, so the answer is judged, not the
        harness; a failure before it went out is the harness's and is raised.
        """
        from mcp.shared.exceptions import McpError

        tap = self.Tap(key=key, permit_meta_key=self.permit_meta_key)
        outcome: dict[str, Any] = {}
        call_ms = 0.0
        tool_listed: bool | None = None
        try:
            with gateway.standard_endpoint_enabled():
                async with gateway.mcp_client_session(
                    tenant, idempotency_key=key, event_hooks=tap.hooks()
                ) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                    tool_listed = any(
                        tool.name == GATEWAY_TOOL_ID for tool in listed.tools
                    )
                    timing = Timing.start()
                    try:
                        result = await session.call_tool(
                            GATEWAY_TOOL_ID,
                            arguments,
                            read_timeout_seconds=timedelta(
                                seconds=self.client_timeout_seconds
                            ),
                            meta={self.permit_meta_key: permit_id},
                        )
                        outcome = {
                            "kind": "result",
                            "result_is_error": bool(result.isError),
                        }
                    except McpError as exc:
                        outcome = {
                            "kind": "mcp_error",
                            "code": exc.error.code,
                            "message": exc.error.message,
                            "data": exc.error.data,
                        }
                    finally:
                        call_ms = timing.elapsed_ms
        except Exception as exc:
            if not tap.request:
                raise
            outcome = outcome or {"kind": "exception", "name": type(exc).__name__}
        seen = self._standard_answer(
            {"surface": self.standard_surface, "latency_ms": call_ms},
            tap.request,
            tap.response,
            outcome,
        )
        return seen, tool_listed

    async def run_configuration(
        self, target: Target, log: EventLog
    ) -> ConfigurationResult:
        configuration = target.configuration.value
        op, settled = self.refund(self.settled_payment_id, amount=self.refund_amount)
        probe = dataclasses.replace(settled, payment_id=self.probe_payment_id)
        changed = tuple(
            name
            for name in (
                "operation_id",
                "customer_id",
                "payment_id",
                "amount",
                "currency",
            )
            if getattr(settled, name) != getattr(probe, name)
        )
        identity = OperationIdentity.first_attempt(op)
        key = identity.idempotency_key
        log.emit(
            "identity.minted",
            f"T23: one key for refund {op}; the mismatch changes only the payment",
            scenario=self.test_id,
            configuration=configuration,
            idempotency_key=key,
            changed_fields=list(changed),
        )
        service = target.downstream.service
        control_op, control_refund = self.refund(
            self.probe_payment_id, amount=self.refund_amount
        )
        control_identity = OperationIdentity.first_attempt(control_op)

        def other_payment_effects() -> int:
            return sum(
                1
                for e in target.ledger.effects()
                if e.payment_id == self.probe_payment_id
            )

        answers: list[SameKeyDifferentPayment.Answer] = []
        attempts: list[AttemptOutcome] = []
        tool_listed: bool | None = None
        dispatches_after_settle: int | None = None
        settle_receipt_outcome: str | None = None
        states: dict[str, Any] = {}
        if not target.uses_gateway:
            first = await target.agent.submit(identity, settled)
            settle_status = first.status
            executions_after_settle = target.ledger.execution_count(op)
            other_before = other_payment_effects()
            dispatches_before = target.injector.dispatch_count(op)
            second = await target.agent.submit(identity.retry(), probe)
            probe_dispatches = target.injector.dispatch_count(op) - dispatches_before
            seen = {
                "surface": self.direct_surface,
                "kind": "result"
                if second.status == "succeeded"
                else ("timeout" if second.status == "timeout" else "refused"),
                "key_header": True,
                "body_key": False,
                "key_matches": second.identity.get("idempotency_key") == key,
                "http_status": second.http_status,
                "reason": second.reason,
                "result_is_error": False,
                "latency_ms": second.latency_ms,
            }
            answers.append(self._answer(seen, {"dispatches": probe_dispatches}))
            attempts = [first, second]
            measurements = await self.measure(target, attempts, operation_ids=[op])
            control = await target.agent.submit(control_identity, control_refund)
            control_status = control.status
        else:
            gateway, tenant, permit = target.require_gateway()
            permit_id = permit["permit_id"]
            settle_seen, _ = await self._rest(
                gateway,
                tenant,
                permit_id=permit_id,
                key=key,
                arguments=settled.as_dict(),
            )
            settle_status = (
                "success"
                if settle_seen["kind"] == "result"
                and not settle_seen.get("result_is_error")
                else settle_seen["kind"]
            )
            settle_receipt_outcome = (settle_seen.get("receipt") or {}).get("outcome")
            executions_after_settle = target.ledger.execution_count(op)
            other_before = other_payment_effects()
            dispatches_after_settle = target.injector.dispatch_count(op)
            attempts.append(
                self._attempt(
                    target,
                    settle_seen,
                    operation_id=op,
                    key=key,
                    documented=self.gateway_reason,
                )
            )
            states["after_settle"] = await self._state(target, op)
            log.emit(
                "attempt.settled",
                f"T23: settled on {self.rest_surface} ({settle_status})",
                scenario=self.test_id,
                configuration=configuration,
            )

            before = states["after_settle"]
            rest_seen, _ = await self._rest(
                gateway, tenant, permit_id=permit_id, key=key, arguments=probe.as_dict()
            )
            after = await self._state(target, op)
            answers.append(self._answer(rest_seen, self._delta(before, after)))
            attempts.append(
                self._attempt(
                    target,
                    rest_seen,
                    operation_id=op,
                    key=key,
                    documented=self.gateway_reason,
                )
            )

            before = after
            messages_seen = await self._messages(
                gateway,
                tenant,
                permit_id=permit_id,
                identity=identity.retry(),
                arguments=probe.as_dict(),
            )
            after = await self._state(target, op)
            answers.append(self._answer(messages_seen, self._delta(before, after)))
            attempts.append(
                self._attempt(
                    target,
                    messages_seen,
                    operation_id=op,
                    key=key,
                    documented=self.gateway_reason,
                )
            )

            before = after
            standard_seen, tool_listed = await self._standard(
                gateway,
                tenant,
                key=key,
                permit_id=permit_id,
                arguments=probe.as_dict(),
            )
            after = await self._state(target, op)
            answers.append(self._answer(standard_seen, self._delta(before, after)))
            attempts.append(
                self._attempt(
                    target,
                    standard_seen,
                    operation_id=op,
                    key=key,
                    documented=self.gateway_reason,
                )
            )
            states["after_probes"] = after
            measurements = await self.measure(target, attempts, operation_ids=[op])

            control_seen, _ = await self._rest(
                gateway,
                tenant,
                permit_id=permit_id,
                key=control_identity.idempotency_key,
                arguments=control_refund.as_dict(),
            )
            control_status = (
                "success"
                if control_seen["kind"] == "result"
                and not control_seen.get("result_is_error")
                else control_seen["kind"]
            )
            states["after_control"] = await self._state(target, op)

        totals = (
            self._delta(states["after_settle"], states["after_probes"])
            if target.uses_gateway
            else None
        )
        observed = self.Observed(
            configuration=configuration,
            uses_gateway=target.uses_gateway,
            changed_fields=changed,
            operation_id_held=probe.operation_id == settled.operation_id,
            native_idempotency=bool(service.native_idempotency),
            native_scope=getattr(service, "native_scope", None)
            if service.native_idempotency
            else None,
            settle_status=settle_status,
            settle_receipt_outcome=settle_receipt_outcome,
            executions_after_settle=executions_after_settle,
            probe_payment_effects_before=other_before,
            dispatches_after_settle=dispatches_after_settle,
            answers=tuple(answers),
            tool_listed=tool_listed,
            executions=target.ledger.execution_count(op),
            probe_payment_effects=sum(
                1
                for e in target.ledger.effects()
                if e.payment_id == self.probe_payment_id and e.operation_id == op
            ),
            dispatch_delta=totals["dispatches"] if totals else None,
            debit_delta=totals["debits"] if totals else None,
            net_debit_delta=totals["net_debits"] if totals else None,
            receipt_delta=totals["receipts"] if totals else None,
            record_delta=totals["idempotency_records"] if totals else None,
            attempt_delta=totals["attempts"] if totals else None,
            permit_delta=totals["permits"] if totals else None,
            control_status=control_status,
            control_executions=target.ledger.execution_count(control_op),
        )
        premise_errors, failures = self.judge(observed)
        if premise_errors:
            verdict = Verdict.ERROR
        elif configuration == Configuration.DIRECT_NAIVE.value:
            verdict = Verdict.OBSERVED
        elif failures:
            verdict = Verdict.FAIL
        else:
            verdict = Verdict.PASS
        status_record = [
            self.compare_with_draft(a, configuration=configuration) for a in answers
        ]
        risks = (
            self.risk_sentences(
                tuple(answers),
                dispatch_delta=totals["dispatches"],
                debit_delta=totals["debits"],
                rows={
                    name: totals[name]
                    for name in (
                        "receipts",
                        "idempotency_records",
                        "attempts",
                        "permits",
                    )
                },
            )
            if totals is not None and verdict is Verdict.PASS
            else []
        )
        observation = self._observation(
            observed, verdict=verdict, premise_errors=premise_errors, failures=failures
        )
        log.emit(
            "verdict",
            f"T23 {configuration}: {verdict.value}",
            scenario=self.test_id,
            configuration=configuration,
            verdict=verdict.value,
        )
        extra = {
            "operation_id": op,
            "idempotency_key": key,
            "settled_refund": settled.as_dict(),
            "probe_refund": probe.as_dict(),
            "changed_fields": list(changed),
            "native": {
                "native_idempotency": observed.native_idempotency,
                "native_scope": observed.native_scope,
            },
            "status_record": status_record,
            "draft_reference": dict(self.draft_reference),
            "documented_answers": dict(self.documented_answers),
            "probes": [asdict(a) for a in answers],
            "tool_listed": tool_listed,
            "downstream_executions_for_operation": observed.executions,
            "executed_payment_ids": [
                e.payment_id for e in target.ledger.effects() if e.operation_id == op
            ],
            "effects_against_probe_payment_before_control": observed.probe_payment_effects,
            "gateway_states": states,
            "gateway_deltas_across_probes": totals,
            "fresh_key_control": {
                "operation_id": control_op,
                "idempotency_key": control_identity.idempotency_key,
                "status": control_status,
                "downstream_executions": observed.control_executions,
            },
            "measurement_window": (
                "Counters, receipts and the gateway view were captured after every "
                "request that carried the reused key and before the fresh-key "
                "control. On the gateway configurations that is the settled call and "
                "the same mismatched request on three routes; on the direct "
                "configurations, the settled call and one mismatched request."
            ),
            "counters_measured_before_control": True,
            "premise_errors": premise_errors,
            "verdict_failures": failures,
        }
        return self.result(
            target,
            verdict=verdict,
            observation=observation,
            measurements=measurements,
            attempts=attempts,
            remaining_risks=risks,
            extra=extra,
        )

    @staticmethod
    def _observation(
        o: SameKeyDifferentPayment.Observed,
        *,
        verdict: Verdict,
        premise_errors: list[str],
        failures: list[str],
    ) -> str:
        if premise_errors:
            return (
                "This run did not measure the scenario. Premise not met: "
                + "; ".join(premise_errors)
                + "."
            )
        cls = SameKeyDifferentPayment

        def answered(a: Any) -> str:
            if a.kind == "timeout":
                return (
                    f"{a.surface} gave no answer within "
                    f"{cls.client_timeout_seconds:g} s"
                )
            if a.kind == "broken" and a.http_status is None:
                return f"{a.surface} broke ({a.reason})"
            return (
                f"{a.surface} answered HTTP {a.http_status}"
                + (f", JSON-RPC {a.jsonrpc_code}" if a.jsonrpc_code is not None else "")
                + (f" ({a.reason})" if a.reason else "")
            )

        routes = "; ".join(answered(a) for a in o.answers)
        text = (
            f"The client settled a refund for payment {cls.settled_payment_id}, "
            "then sent the same key with only the payment changed to "
            f"{cls.probe_payment_id}. {routes}. "
        )
        if verdict is Verdict.OBSERVED:
            counted = (
                f"The effect ledger recorded {o.executions} execution(s) under the "
                f"operation, {o.probe_payment_effects} of them against the other "
                "payment"
            )
            if o.executions == 2 and o.probe_payment_effects == 1:
                return (
                    text + counted + ": the counted second effect is a different "
                    "refund under the same operation id, not a repeat of the first."
                )
            return text + counted + "."
        if verdict is Verdict.PASS:
            if not o.uses_gateway:
                return (
                    text + f"Independent instruments: the effect ledger recorded "
                    f"{o.executions} execution(s) and none against the other "
                    "payment. The native baseline's answer is recorded in "
                    "extra.status_record and not compared with draft-09."
                )
            return (
                text + f"Independent instruments: the effect ledger recorded "
                f"{o.executions} execution(s) and none against the other payment; "
                f"the fault layer saw {o.dispatch_delta} additional dispatches and "
                f"the gateway {o.debit_delta} additional debits. Gateway-reported: "
                f"the mismatches added {o.receipt_delta} receipt(s), "
                f"{o.record_delta} governed record(s), {o.attempt_delta} "
                f"dispatch attempt(s) and {o.permit_delta} permit(s). The HTTP "
                "status of each refusal is recorded against IETF draft-09 in "
                "extra.status_record; that comparison does not decide this "
                "verdict."
            )
        return text + "Guarantee not met: " + "; ".join(failures) + "."
