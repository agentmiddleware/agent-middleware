"""Opt-in, read-only provider observations for a single wallet and tool.

Only operator registration supplies credentials. No observation path can call
the tool. The Calendar contract is a draft and only accepts a mock transport.
The Stripe observer only accepts test keys and test mode objects.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.services.signing_keys import sha256_hex

CALENDAR_CONTRACT = "nalvis:calendar-create@1"
CALENDAR_SOURCE = "google-calendar:events.get"
# Source labels an external evidence submitter may claim for the Calendar
# contract. The contract's observation procedure is events.list (private
# property filter) followed by events.get for a found event, so a signed
# artifact names the operations it actually performed: both, or the list
# query alone for an attempt that found nothing. CALENDAR_SOURCE stays the
# canonical label the gateway's own read-back adapter emits.
CALENDAR_SUBMITTER_SOURCES = frozenset(
    {
        CALENDAR_SOURCE,
        "google-calendar:events.list",
        "google-calendar:events.list+events.get",
    }
)
CALENDAR_ASSERTIONS = (
    "correlated-event-exists",
    "start-equals-intended",
    "end-equals-intended",
    "correlation-marker-equals-operation",
    "intended-calendar",
    "summary-equals-intended",
    "exactly-one-non-cancelled-correlated-event",
)
# The original assertion set for the Calendar contract: the seven above
# without summary-equals-intended. The agreed amw-evidence-v0.1 test package
# and the artifacts signed against it carry this six-assertion set, and the
# contract accepts it for the repeat run. summary-equals-intended joins in
# the next contract revision, which will retire this set.
CALENDAR_ASSERTIONS_ORIGINAL = tuple(
    name for name in CALENDAR_ASSERTIONS if name != "summary-equals-intended"
)
STRIPE_CONTRACT = "stripe:test-refund@1"
STRIPE_SOURCE = "stripe:refunds.list"
STRIPE_SUBMITTER_SOURCES = frozenset({STRIPE_SOURCE})
STRIPE_ASSERTIONS = (
    "correlated-refund-succeeded",
    "amount-equals-intended",
    "currency-equals-intended",
    "correlation-marker-equals-operation",
    "intended-payment",
    "exactly-one-correlated-refund",
)
_MAX_PAGES = 10
_MAX_BYTES = 512 * 1024
_INVALID = "invalid_intended_effect"


@dataclass(frozen=True)
class Observation:
    verdict: Literal["PASS", "FAIL", "NO_EVIDENCE"]
    observation_source: str
    evidence_ref: str | None
    observed_effect_digest: str | None
    assertion_results: list[dict[str, str]]


def _object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(_INVALID)
    return value


def _text(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(_INVALID)
    return value


def _instant(value: object) -> str:
    date = _text(_object(value).get("dateTime"))
    if not re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)", date
    ):
        raise ValueError(_INVALID)
    try:
        return (
            datetime.fromisoformat(date)
            .astimezone(UTC)
            .isoformat()
            .replace("+00:00", "Z")
        )
    except (ValueError, OverflowError):
        raise ValueError(_INVALID) from None


def calendar_arguments(
    arguments: dict[str, Any], business_operation_id: str
) -> dict[str, Any]:
    """Merge the authorized marker without changing the caller's request."""
    extended = _object(_object(arguments).get("extendedProperties", {}))
    private = _object(extended.get("private", {}))
    op = _text(business_operation_id)
    # Only the partner may stamp the invocation ID from trusted MCP metadata.
    if "amw_invocation_id" in private or private.get("business_operation_id", op) != op:
        raise ValueError(_INVALID)
    return {
        **arguments,
        "extendedProperties": {
            **extended,
            "private": {**private, "business_operation_id": op},
        },
    }


def intended_effect(
    contract: str, arguments: dict[str, Any], business_operation_id: str
) -> dict[str, Any]:
    """Project only the contract fields. Never save arbitrary tool arguments."""
    args = _object(arguments)
    marker = {"business_operation_id": _text(business_operation_id)}
    if contract == CALENDAR_CONTRACT:
        calendar_arguments(args, business_operation_id)
        calendar_id = _text(args.get("calendar_id"))
        if calendar_id in (".", ".."):
            raise ValueError(_INVALID)
        start, end = _instant(args.get("start")), _instant(args.get("end"))
        if datetime.fromisoformat(start) >= datetime.fromisoformat(end):
            raise ValueError(_INVALID)
        effect: dict[str, Any] = {
            "calendar_id": calendar_id,
            "start": {"dateTime": start},
            "end": {"dateTime": end},
            "extendedProperties": {"private": marker},
        }
        if "summary" in args:
            effect["summary"] = _text(args["summary"])
        return effect
    if contract == STRIPE_CONTRACT:
        payment = _text(args.get("payment_intent"))
        amount = args.get("amount")
        currency = _text(args.get("currency"))
        if (
            not re.fullmatch(r"pi_[A-Za-z0-9_]+", payment)
            or type(amount) is not int
            or not 1 <= amount < 10**8
            or not re.fullmatch(r"[a-z]{3}", currency)
            or _object(args.get("metadata", {})).get(
                "business_operation_id", business_operation_id
            )
            != business_operation_id
        ):
            raise ValueError(_INVALID)
        return {
            "payment_intent": payment,
            "amount": amount,
            "currency": currency,
            "metadata": marker,
        }
    raise ValueError(_INVALID)


def verify_assertions(
    contract: str,
    verdict: str,
    assertion_results: list[dict[str, str]],
    intended_effect_digest: str,
    observed_effect_digest: str | None,
) -> bool:
    """Check the complete assertion set and require positive proof for mismatch."""
    accepted = {
        CALENDAR_CONTRACT: (CALENDAR_ASSERTIONS, CALENDAR_ASSERTIONS_ORIGINAL),
        STRIPE_CONTRACT: (STRIPE_ASSERTIONS,),
    }.get(contract)
    if not accepted:
        return False
    names = next(
        (
            candidate
            for candidate in accepted
            if len(assertion_results) == len(candidate)
        ),
        None,
    )
    if names is None:
        return False
    by_id = {}
    for entry in assertion_results:
        if not isinstance(entry, dict) or entry.keys() != {"assertion_id", "result"}:
            return False
        name, result = entry["assertion_id"], entry["result"]
        if (
            name not in names
            or name in by_id
            or result not in ("satisfied", "contradicted", "unestablished")
        ):
            return False
        by_id[name] = result
    if not re.fullmatch("[0-9a-f]{64}", intended_effect_digest):
        return False
    if verdict == "NO_EVIDENCE":
        return observed_effect_digest is None and set(by_id.values()) == {
            "unestablished"
        }
    if not observed_effect_digest or not re.fullmatch(
        "[0-9a-f]{64}", observed_effect_digest
    ):
        return False
    same = observed_effect_digest == intended_effect_digest
    if verdict == "PASS":
        return same and set(by_id.values()) == {"satisfied"}
    # The existence and exact operation marker assertions must both hold.
    # A duplicate may have identical individual effects. The multiplicity
    # assertion is independent of the digest of any one matching event.
    return (
        verdict == "FAIL"
        and by_id[names[0]] == by_id[names[3]] == "satisfied"
        and "contradicted" in by_id.values()
        and (not same or by_id[names[-1]] == "contradicted")
    )


def _observation(
    source: str,
    expected: dict[str, Any],
    matches: dict[str, dict[str, Any]],
    invocation_ref: str | None = None,
) -> Observation:
    calendar = source == CALENDAR_SOURCE
    names = CALENDAR_ASSERTIONS if calendar else STRIPE_ASSERTIONS
    if not matches:
        return Observation(
            "NO_EVIDENCE",
            source,
            None,
            None,
            [{"assertion_id": name, "result": "unestablished"} for name in names],
        )
    ref = invocation_ref or min(matches)
    effect = matches[ref]
    fields = (
        ("start", "end", "calendar_id")
        if calendar
        else ("amount", "currency", "payment_intent")
    )
    first, second, target = (effect[k] == expected[k] for k in fields)
    checks = [True, first, second, True, target]
    if calendar:
        # The digest commits to both the presence and value of the optional summary.
        checks.append(effect.get("summary") == expected.get("summary"))
    checks.append(len(matches) == 1)
    digest = sha256_hex(effect)
    if len(matches) != 1:
        digest = sha256_hex({"effects": [matches[k] for k in sorted(matches)]})
    return Observation(
        "PASS" if all(checks) and digest == sha256_hex(expected) else "FAIL",
        source,
        ref,
        digest,
        [
            {"assertion_id": name, "result": "satisfied" if ok else "contradicted"}
            for name, ok in zip(names, checks, strict=True)
        ],
    )


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate_provider_field")
    return result


async def _get(
    client: httpx.AsyncClient, url: str, params: dict[str, str] | None = None
) -> dict[str, Any]:
    async with client.stream("GET", url, params=params) as response:
        if (
            response.status_code != 200
            or response.headers.get("content-encoding", "identity").lower()
            != "identity"
        ):
            raise ValueError("provider_unavailable")
        body = bytearray()
        async for chunk in response.aiter_bytes():
            if len(body) + len(chunk) > _MAX_BYTES:
                raise ValueError("provider_response_too_large")
            body.extend(chunk)
    return _object(json.loads(body, object_pairs_hook=_unique_fields))


@dataclass(frozen=True)
class StripeTestRefundAdapter:
    """Read all pages for the authorized payment, never create or retry a refund."""

    key: SecretStr = field(repr=False)
    transport: httpx.AsyncBaseTransport | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not re.fullmatch(
            r"(?:sk|rk|rkcs)_test_[A-Za-z0-9_]+", self.key.get_secret_value()
        ):
            raise ValueError("stripe_test_key_required")

    async def observe(
        self,
        client: httpx.AsyncClient,
        expected: dict[str, Any],
        op: str,
        invocation_id: str,
    ) -> Observation | None:
        # Refund objects do not carry a livemode flag. Bind the read to a
        # test PaymentIntent before evaluating any refund in the list.
        payment_id = _text(expected["payment_intent"])
        if not re.fullmatch(r"pi_[A-Za-z0-9_]+", payment_id):
            return None
        payment = await _get(
            client, "https://api.stripe.com/v1/payment_intents/" + payment_id
        )
        if payment.get("id") != payment_id or payment.get("livemode") is not False:
            return None
        params = {"payment_intent": payment_id, "limit": "100"}
        invocation_ref: str | None = None
        seen: set[str] = set()
        matches = {}
        for _ in range(_MAX_PAGES):
            page = await _get(client, "https://api.stripe.com/v1/refunds", params)
            records = page.get("data")
            if not isinstance(records, list) or type(page.get("has_more")) is not bool:
                return None
            for raw in records:
                refund = _object(raw)
                ref = _text(refund.get("id"))
                if (
                    ref in seen
                    or not re.fullmatch(r"re_[A-Za-z0-9_]{1,253}", ref)
                    or refund.get("livemode", False) is not False
                    or refund.get("payment_intent") != params["payment_intent"]
                ):
                    return None
                seen.add(ref)
                metadata = _object(refund.get("metadata") or {})
                if metadata.get("business_operation_id") != op:
                    continue
                if refund.get("status") != "succeeded":
                    return None
                # At least one record must identify this particular invocation.
                # A second effect for the same operation is a mismatch even
                # when it was created under another invocation.
                matches[ref] = intended_effect(STRIPE_CONTRACT, refund, op)
                if metadata.get("amw_invocation_id") == invocation_id:
                    invocation_ref = min(ref, invocation_ref or ref)
            if not page["has_more"]:
                if not invocation_ref:
                    return _observation(STRIPE_SOURCE, expected, {})
                return _observation(STRIPE_SOURCE, expected, matches, invocation_ref)
            if not records:
                return None
            params["starting_after"] = records[-1]["id"]
        return None


@dataclass(frozen=True)
class CalendarAdapter:
    """Draft only. Lookup by exact private marker, then verify events.get."""

    key: SecretStr = field(repr=False)
    calendar_id: str
    transport: httpx.MockTransport = field(repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.transport, httpx.MockTransport):
            raise ValueError("calendar_contract_pending")

    async def observe(
        self,
        client: httpx.AsyncClient,
        expected: dict[str, Any],
        op: str,
        invocation_id: str,
    ) -> Observation | None:
        if self.calendar_id != expected["calendar_id"]:
            return None
        endpoint = (
            "https://www.googleapis.com/calendar/v3/calendars/"
            + quote(self.calendar_id, safe="")
            + "/events"
        )
        params = {
            "privateExtendedProperty": f"business_operation_id={op}",
            "showDeleted": "false",
        }
        invocation_ref: str | None = None
        seen: set[str] = set()
        matches = {}
        for _ in range(_MAX_PAGES):
            page = await _get(client, endpoint, params)
            records = page.get("items")
            if not isinstance(records, list):
                return None
            for raw in records:
                record = _object(raw)
                if record.get("status") == "cancelled":
                    continue
                marker = _object(
                    _object(record.get("extendedProperties", {})).get("private", {})
                )
                if marker.get("business_operation_id") != op:
                    continue
                ref = _text(record.get("id"))
                if ref in seen or not re.fullmatch("[a-zA-Z0-9_-]{1,256}", ref):
                    return None
                seen.add(ref)
                event = await _get(client, endpoint + "/" + ref)
                if event.get("id") != ref or event.get("status") not in (
                    "confirmed",
                    "tentative",
                ):
                    return None
                # Check the authoritative event, not the search result. The
                # provider's invocation marker is outside the business digest.
                extended = _object(event.pop("extendedProperties", None))
                private = _object(extended.get("private"))
                if private.get("business_operation_id") != op:
                    return None
                matches[ref] = intended_effect(
                    CALENDAR_CONTRACT, {**event, "calendar_id": self.calendar_id}, op
                )
                if private.get("amw_invocation_id") == invocation_id:
                    invocation_ref = min(ref, invocation_ref or ref)
            if "nextPageToken" not in page:
                # Count every correlated event for duplicate detection, but a
                # different invocation alone proves nothing about this receipt.
                if not invocation_ref:
                    return _observation(CALENDAR_SOURCE, expected, {})
                return _observation(CALENDAR_SOURCE, expected, matches, invocation_ref)
            params["pageToken"] = _text(page["nextPageToken"])
        return None


Adapter = CalendarAdapter | StripeTestRefundAdapter
_registry: dict[tuple[str, str], tuple[str, Adapter]] = {}


def register_read_back(
    *, wallet_id: str, tool: str, effect_contract_ref: str, adapter: Adapter
) -> None:
    binding = (_text(wallet_id), _text(tool))
    contract = (
        CALENDAR_CONTRACT if isinstance(adapter, CalendarAdapter) else STRIPE_CONTRACT
    )
    if effect_contract_ref != contract or not isinstance(
        adapter, (CalendarAdapter, StripeTestRefundAdapter)
    ):
        raise ValueError("provider_contract_mismatch")
    if binding in _registry:
        raise ValueError("provider_already_registered")
    _registry[binding] = (contract, adapter)


def unregister_read_back(*, wallet_id: str, tool: str) -> None:
    _registry.pop((wallet_id, tool), None)


def get_read_back_contract(wallet_id: str, tool: str) -> str | None:
    binding = _registry.get((wallet_id, tool))
    return binding[0] if binding else None


def register_stripe_test_observers(
    *, wallet_id: str, key: SecretStr, tools: dict[str, str]
) -> list[str]:
    adapter = StripeTestRefundAdapter(key)
    names = [name for name, contract in tools.items() if contract == STRIPE_CONTRACT]
    if not names or any((_text(wallet_id), _text(name)) in _registry for name in names):
        raise ValueError("invalid_stripe_observer_binding")
    for name in names:
        register_read_back(
            wallet_id=wallet_id,
            tool=name,
            effect_contract_ref=STRIPE_CONTRACT,
            adapter=adapter,
        )
    return names


async def read_back(
    *,
    wallet_id: str,
    tool: str,
    business_operation_id: str,
    invocation_id: str,
    intended_effect: dict[str, Any],
    effect_contract_ref: str,
) -> Observation | None:
    binding = _registry.get((wallet_id, tool))
    if not binding or binding[0] != effect_contract_ref or not invocation_id:
        return None
    _, adapter = binding
    token = adapter.key.get_secret_value()
    if not token.strip():
        return None
    try:
        async with (
            asyncio.timeout(10),
            httpx.AsyncClient(
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept-Encoding": "identity",
                },
                transport=adapter.transport,
                follow_redirects=False,
                trust_env=False,
                timeout=4,
            ) as client,
        ):
            observation = await adapter.observe(
                client, intended_effect, business_operation_id, invocation_id
            )
            if (
                observation
                and observation.evidence_ref
                and token in observation.evidence_ref
            ):
                return None
            return observation
    except (
        httpx.HTTPError,
        TimeoutError,
        KeyError,
        ValueError,
        TypeError,
        RecursionError,
    ):
        # Never disclose provider URLs, credentials, or raw response data.
        return None
