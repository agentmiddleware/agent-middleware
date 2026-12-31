"""Independent read back: did the effect a receipt speaks for actually land?

A gateway receipt says what the gateway saw: ``success`` means a valid
response reached it, ``delivery_uncertain`` means it cannot know. Neither
proves the downstream effect. This module checks the effect from outside the
gateway, the way a separate party with read access to the system of record
would, and records what it found.

What it uses, and what it deliberately does not:

* **What was asked for** comes from the calling agent's own journal
  (:attr:`failure_lab.gateway.Tenant.call_journal`), never from the gateway.
  Each journal entry is bound to its receipt by recomputing the receipt's
  signed ``request_hash`` from the entry, so the arguments checked are the
  arguments the receipt signed.
* **Which receipts** come from the same journal, and each one is fetched as a
  portable bundle and signature checked with the lab's own verifier
  (:mod:`failure_lab.verifier`), which shares no code with the gateway or its
  SDK, before it is used. The read is also fed to that verifier as its
  independent downstream observation, so its
  ``DOWNSTREAM_EXECUTION_ESTABLISHED`` claim is reported next to the verdict.
  When several receipts share the operation the read is withheld, and that
  claim stays ``NOT_ESTABLISHED`` for each of them.
* **What landed** comes from the tool's read only ``GET /refunds`` lookup,
  behind the tool's own credential. The lab's ``/__lab/effects`` route and
  the control token are never used here; :func:`grade` uses the ledger only
  after every verdict is decided.

Verdicts, one per receipt but about the receipt's operation, from two lookups taken ``settle_seconds`` apart:

* ``effect_confirmed``: exactly one refund for the operation, and amount,
  currency, customer and payment all match the signed arguments.
* ``effect_absent``: no refund for the operation in either lookup.
* ``effect_mismatch``: exactly one refund, but a field differs.
* ``effect_duplicated``: more than one refund for the operation.
* ``unverified``: the receipt, its binding or the lookup could not be
  established, or the two lookups disagreed. A journaled call that got no
  receipt back is also reported, as ``unverified``, so it is counted rather than
  left out.

For a ``delivery_uncertain`` receipt that is the only receipt for its
operation and whose verdict is ``effect_confirmed`` or ``effect_absent``, the
checker also signs a resolution-v0.1 record
(``confirmed_success`` or ``confirmed_not_delivered``) with its own Ed25519
key, chained per wallet, and checks it with the SDK's ``verify_resolution``
to confirm the project's own verifier accepts it.
The other verdicts, and every receipt that is not ``delivery_uncertain``,
have no value in resolution-v0.1, and a verdict shared by several receipts
cannot be pinned on one of them. No record is signed in those cases and the
report says why.

Nothing here changes a scenario verdict, a charge, a receipt or a ledger row.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import httpx
from amw import key_set_from_document, verify_resolution
from b2a_sdk.jcs import dumps_text as canonical_json
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from failure_lab import verifier as lab_verifier
from failure_lab.configurations import READBACK_KEY
from failure_lab.gateway import DOWNSTREAM_BASE_URL
from failure_lab.refund_tool import REST_PATH

if TYPE_CHECKING:
    from failure_lab.configurations import Target
    from failure_lab.effect_ledger import EffectLedger

READBACK_VERSION = "failure-lab-readback/1"

EFFECT_CONFIRMED = "effect_confirmed"
EFFECT_ABSENT = "effect_absent"
EFFECT_MISMATCH = "effect_mismatch"
EFFECT_DUPLICATED = "effect_duplicated"
UNVERIFIED = "unverified"
VERDICTS = (
    EFFECT_CONFIRMED,
    EFFECT_ABSENT,
    EFFECT_MISMATCH,
    EFFECT_DUPLICATED,
    UNVERIFIED,
)

#: The refund fields compared against the receipt's signed arguments.
MATCH_FIELDS = ("amount", "currency", "customer_id", "payment_id")

#: Receipt outcomes that say something about whether an effect exists.
#: Denials and refused charges never dispatched, so there is nothing to read.
CHECKED_RECEIPT_OUTCOMES = frozenset(
    {"success", "delivery_uncertain", "failed_refunded", "response_rejected"}
)

#: What each receipt outcome leads a reader to expect, used only to say
#: whether the verdict agrees with the receipt.
_RECEIPT_IMPLIES = {
    "success": EFFECT_CONFIRMED,
    "failed_refunded": EFFECT_ABSENT,
}

_RESOLUTION_OUTCOMES = {
    EFFECT_CONFIRMED: "confirmed_success",
    EFFECT_ABSENT: "confirmed_not_delivered",
}

DEFAULT_SETTLE_SECONDS = 0.25


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _utc_now() -> str:
    """resolution-v0.1 time: ``+00:00``, never ``Z``."""
    return datetime.now(timezone.utc).isoformat()


def journal_request_hash(entry: dict[str, Any]) -> str:
    """The ``request_hash`` a governed call with this journal entry signs.

    The gateway hashes ``{tool_name, arguments, wallet_id, permit_id}`` with
    the same canonical JSON (``app/routers/mcp.py``). Recomputing it here is
    what ties the agent's own record of a call to one signed receipt.
    """
    return _sha256_hex(
        canonical_json(
            {
                "tool_name": entry["tool"],
                "arguments": entry["arguments"],
                "wallet_id": entry["wallet_id"],
                "permit_id": entry["permit_id"],
            }
        )
    )


@dataclass
class CheckerKey:
    """The checker's own signing key. Generated per run, never written out."""

    private_key: Ed25519PrivateKey
    kid: str
    public_key_b64: str

    @classmethod
    def generate(cls) -> CheckerKey:
        private_key = Ed25519PrivateKey.generate()
        raw = private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        return cls(
            private_key=private_key,
            kid="readback-" + hashlib.sha256(raw).hexdigest()[:16],
            public_key_b64=base64.b64encode(raw).decode("ascii"),
        )

    def key_set_entry(self) -> dict[str, Any]:
        return {
            "kid": self.kid,
            "alg": "Ed25519",
            "status": "active",
            "public_key_b64": self.public_key_b64,
            "use": "failure lab read back resolutions",
        }

    def sign(self, signing_input: str) -> str:
        signature = self.private_key.sign(signing_input.encode("utf-8"))
        return base64.b64encode(signature).decode("ascii")


@dataclass
class _Chain:
    """Per wallet resolution chain state, as resolution-v0.1 requires."""

    sequence: int = 0
    head_hash: str | None = None


def build_resolution(
    *,
    key: CheckerKey,
    chain: _Chain,
    receipt_bundle: dict[str, Any],
    receipt_claims: dict[str, Any],
    outcome: str,
) -> dict[str, Any]:
    """Sign one resolution-v0.1 record with the checker's key.

    Follows ``spec/resolution-v0.1.md`` field for field: the two stage
    ``payload_hash``, the exact canonical ``signing_input``, and a
    ``prev_hash`` chain per wallet starting at sequence 1.
    """
    signed: dict[str, Any] = {
        "version": "resolution-v0.1",
        "resolution_id": f"rsl_{uuid.uuid4().hex}",
        "receipt_id": receipt_claims["receipt_id"],
        "wallet_id": receipt_claims["wallet_id"],
        "sequence": chain.sequence + 1,
        "prev_hash": chain.head_hash,
        "receipt_hash": _sha256_hex(receipt_bundle["signing_input"]),
        "outcome": outcome,
        "created_at": _utc_now(),
        "alg": "Ed25519",
        "kid": key.kid,
    }
    signed["payload_hash"] = _sha256_hex(canonical_json(signed))
    signing_input = canonical_json(signed)
    resolution_hash = _sha256_hex(signing_input)
    chain.sequence += 1
    chain.head_hash = resolution_hash
    return {
        **signed,
        "signing_input": signing_input,
        "signature": key.sign(signing_input),
        "canonicalization": "awi-canonical-json/1",
        "resolution_hash": resolution_hash,
        "issuer": "failure-lab-readback",
    }


@dataclass(frozen=True)
class Lookup:
    """One read of the tool's refund list for an operation."""

    ok: bool
    refunds: tuple[dict[str, Any], ...] = ()
    http_status: int | None = None
    error: str | None = None
    response_sha256: str | None = None
    observed_at: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "http_status": self.http_status,
            "error": self.error,
            "refund_ids": [r.get("refund_id") for r in self.refunds],
            "response_sha256": self.response_sha256,
            "observed_at": self.observed_at,
        }


async def lookup_refunds(client: httpx.AsyncClient, operation_id: str) -> Lookup:
    observed_at = _utc_now()
    try:
        response = await client.get(REST_PATH, params={"operation_id": operation_id})
    except httpx.HTTPError as exc:
        return Lookup(ok=False, error=f"{type(exc).__name__}", observed_at=observed_at)
    digest = hashlib.sha256(response.content).hexdigest()
    if response.status_code != 200:
        return Lookup(
            ok=False,
            http_status=response.status_code,
            error="lookup_refused",
            response_sha256=digest,
            observed_at=observed_at,
        )
    try:
        body = response.json()
        data = body["data"]
        if not isinstance(data, list) or not all(isinstance(r, dict) for r in data):
            raise TypeError("data is not a list of objects")
    except (ValueError, KeyError, TypeError) as exc:
        return Lookup(
            ok=False,
            http_status=response.status_code,
            error=f"malformed_lookup: {exc}",
            response_sha256=digest,
            observed_at=observed_at,
        )
    correlated = tuple(r for r in data if r.get("operation_id") == operation_id)
    return Lookup(
        ok=True,
        refunds=correlated,
        http_status=response.status_code,
        response_sha256=digest,
        observed_at=observed_at,
    )


def decide(
    rows: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    arguments: dict[str, Any],
) -> tuple[str, str]:
    """The verdict rule, applied to one settled list of refunds.

    Shared by the checker and by :func:`grade`, so a grading difference can
    only come from what was read, never from a different rule.
    """
    if not rows:
        return EFFECT_ABSENT, "no refund recorded for the operation"
    if len(rows) > 1:
        return EFFECT_DUPLICATED, f"{len(rows)} refunds recorded for one operation"
    row = rows[0]
    differing = [name for name in MATCH_FIELDS if row.get(name) != arguments.get(name)]
    if differing:
        return (
            EFFECT_MISMATCH,
            "refund differs from the signed arguments in " + ", ".join(differing),
        )
    return EFFECT_CONFIRMED, "one refund, every compared field matches"


def _refund_ids(lookup: Lookup) -> list[str]:
    return sorted(str(r.get("refund_id")) for r in lookup.refunds)


async def check_target(
    target: Target,
    *,
    key: CheckerKey,
    settle_seconds: float = DEFAULT_SETTLE_SECONDS,
) -> dict[str, Any]:
    """Check every receipt the agent holds for this gateway configuration."""
    gateway, tenant, _ = target.require_gateway()
    trust_keys = await gateway.trust_keys()
    # Receipts are checked with the lab's own verifier, which shares no code
    # with the gateway or its SDK. The SDK is used only to confirm that each
    # signed resolution is a valid resolution-v0.1 record to the verifier
    # the project ships.
    gateway_keys = lab_verifier.parse_key_document(trust_keys)
    merged_keys = key_set_from_document(
        {"keys": [*trust_keys.get("keys", []), key.key_set_entry()]}
    )
    journal = list(tenant.call_journal)
    by_hash: dict[str, dict[str, Any]] = {}
    for entry in journal:
        by_hash.setdefault(journal_request_hash(entry), entry)
    receipt_ids: list[str] = []
    no_receipt: list[tuple[int, dict[str, Any]]] = []
    per_operation: dict[str, set[str]] = {}
    for index, entry in enumerate(journal):
        rid = entry.get("receipt_id")
        if rid and rid not in receipt_ids:
            receipt_ids.append(rid)
        elif not rid:
            no_receipt.append((index, entry))
        operation_id = entry.get("arguments", {}).get("operation_id")
        if rid and isinstance(operation_id, str):
            per_operation.setdefault(operation_id, set()).add(rid)
    receipts_per_operation = {op: len(ids) for op, ids in per_operation.items()}

    chain = _Chain()
    entries: list[dict[str, Any]] = []
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=target.downstream.asgi),
        base_url=DOWNSTREAM_BASE_URL,
        headers={"Authorization": f"Bearer {target.downstream.bearer_token}"},
    ) as client:
        for receipt_id in receipt_ids:
            entries.append(
                await _check_receipt(
                    receipt_id,
                    gateway=gateway,
                    tenant=tenant,
                    client=client,
                    gateway_keys=gateway_keys,
                    merged_keys=merged_keys,
                    by_hash=by_hash,
                    receipts_per_operation=receipts_per_operation,
                    key=key,
                    chain=chain,
                    settle_seconds=settle_seconds,
                )
            )
    receipts_checked = len(entries)
    entries.extend(_no_receipt_entry(index, call) for index, call in no_receipt)
    return {
        "version": READBACK_VERSION,
        "checker": {"kid": key.kid, "key_set": {"keys": [key.key_set_entry()]}},
        "gateway_trust_keys": trust_keys,
        "settle_seconds": settle_seconds,
        "journal_calls": len(journal),
        "receipts_checked": receipts_checked,
        "calls_without_receipt": len(no_receipt),
        "entries": entries,
    }


def _no_receipt_entry(index: int, call: dict[str, Any]) -> dict[str, Any]:
    """A journaled call that never got a receipt back is unverified, not skipped.

    With no receipt there is no signed ``request_hash`` to bind the call to,
    so nothing about its effect can be pinned on it. Leaving it out would
    make the decided verdicts look like the whole run.
    """
    arguments = call.get("arguments") or {}
    operation_id = arguments.get("operation_id")
    return {
        "receipt_id": None,
        "journal_index": index,
        "operation_id": operation_id if isinstance(operation_id, str) else None,
        "journal_arguments": dict(arguments),
        "request_hash_bound": False,
        "verdict": UNVERIFIED,
        "reason": (
            "no receipt was returned for this call, so there is nothing signed "
            "to bind it to"
        ),
        "resolution": None,
        "resolution_note": "no receipt, nothing to resolve",
    }


async def _check_receipt(
    receipt_id: str,
    *,
    gateway: Any,
    tenant: Any,
    client: httpx.AsyncClient,
    gateway_keys: dict[str, Any],
    merged_keys: dict[str, Any],
    by_hash: dict[str, dict[str, Any]],
    receipts_per_operation: dict[str, int],
    key: CheckerKey,
    chain: _Chain,
    settle_seconds: float,
) -> dict[str, Any]:
    entry: dict[str, Any] = {"receipt_id": receipt_id}

    def unverified(reason: str) -> dict[str, Any]:
        entry.update(verdict=UNVERIFIED, reason=reason, resolution=None)
        entry.setdefault("resolution_note", "no verdict, nothing to sign")
        return entry

    try:
        bundle = await gateway.portable_receipt(tenant, receipt_id)
    except httpx.HTTPError as exc:
        return unverified(f"portable receipt unavailable: {type(exc).__name__}")
    entry["portable_receipt"] = bundle
    receipt = lab_verifier.verify(bundle, gateway_keys)
    entry["receipt_signature"] = receipt.signature.status.value
    if not receipt.signature_valid or receipt.signed_payload is None:
        return unverified(f"receipt signature not verified: {receipt.signature.reason}")
    claims = receipt.signed_payload
    outcome = claims.get("outcome")
    entry["receipt_outcome"] = outcome
    if outcome not in CHECKED_RECEIPT_OUTCOMES:
        entry.update(
            verdict=None,
            reason=f"receipt outcome {outcome!r} never dispatched, nothing to read",
            resolution=None,
        )
        return entry
    call = by_hash.get(str(claims.get("request_hash")))
    if call is None:
        return unverified(
            "no call in the agent journal matches the signed request_hash"
        )
    arguments = call["arguments"]
    operation_id = arguments.get("operation_id")
    entry["operation_id"] = operation_id
    entry["signed_arguments"] = dict(arguments)
    entry["request_hash_bound"] = True
    if not isinstance(operation_id, str) or not operation_id:
        return unverified("the signed arguments carry no operation_id")

    first = await lookup_refunds(client, operation_id)
    await asyncio.sleep(settle_seconds)
    second = await lookup_refunds(client, operation_id)
    entry["lookups"] = [first.as_dict(), second.as_dict()]
    if not (first.ok and second.ok):
        return unverified("the refund lookup failed")
    if _refund_ids(first) != _refund_ids(second):
        return unverified("the two lookups disagreed, so the effect was not settled")

    verdict, reason = decide(second.refunds, arguments)
    entry.update(verdict=verdict, reason=reason)
    # The lookup is keyed by operation, and a refund row names no dispatch.
    # When several receipts share the operation (a failed attempt and its
    # retry, say), the verdict describes the operation and cannot be pinned
    # on any one of those receipts.
    shared = receipts_per_operation.get(operation_id, 1)
    entry["receipts_for_operation"] = shared
    if shared > 1:
        # Verified without the read: feeding it in would establish an execution
        # for a receipt that may never have dispatched.
        entry["lab_verifier"] = receipt.as_dict()
        entry["agrees_with_receipt"] = None
        entry["resolution"] = None
        entry["resolution_note"] = (
            f"{shared} receipts share operation {operation_id!r} and a refund row "
            "names no dispatch, so the verdict describes the operation and is "
            "neither compared with this receipt nor signed"
        )
        return entry
    # The lab verifier's DOWNSTREAM_EXECUTION_ESTABLISHED claim, fed with this
    # read instead of the ledger: the slot it documents for an independent
    # observation of the downstream system.
    observed = lab_verifier.verify(
        bundle,
        gateway_keys,
        downstream_observation={
            "executions": len(second.refunds),
            "operation_id": operation_id,
            "source": "the tool's read only refund lookup",
            "receipt_id": receipt_id,
        },
    )
    entry["lab_verifier"] = observed.as_dict()
    implied = _RECEIPT_IMPLIES.get(str(outcome))
    entry["agrees_with_receipt"] = None if implied is None else verdict == implied

    resolution_outcome = _RESOLUTION_OUTCOMES.get(verdict)
    if outcome != "delivery_uncertain":
        entry["resolution"] = None
        entry["resolution_note"] = (
            f"resolution-v0.1 applies only to delivery_uncertain receipts; this "
            f"receipt is {outcome!r}, so the verdict is reported but not signed"
        )
        return entry
    if resolution_outcome is None:
        entry["resolution"] = None
        entry["resolution_note"] = (
            f"resolution-v0.1 has no outcome for {verdict}, so it is reported "
            "but not signed"
        )
        return entry
    record = build_resolution(
        key=key,
        chain=chain,
        receipt_bundle=bundle,
        receipt_claims=claims,
        outcome=resolution_outcome,
    )
    checked = verify_resolution(record, bundle, merged_keys)
    entry["resolution"] = record
    entry["resolution_verification"] = {
        "status": checked.status.value,
        "reason": checked.reason,
        "verifier": "b2a_sdk.resolution_verifier.verify_resolution",
    }
    return entry


def grade(report: dict[str, Any], ledger: EffectLedger) -> dict[str, Any]:
    """Score every decided verdict against the lab's ground truth ledger.

    Runs only after :func:`check_target` has returned, and applies the same
    :func:`decide` rule to the ledger's rows. ``unverified`` is never scored
    as right or wrong; it is counted separately.
    """
    counts = {"correct": 0, "wrong": 0, "unverified": 0, "not_applicable": 0}
    for entry in report["entries"]:
        verdict = entry.get("verdict")
        operation_id = entry.get("operation_id")
        if verdict is None or operation_id is None:
            entry["ground_truth"] = None
            entry["correct"] = None
            counts["not_applicable" if verdict is None else "unverified"] += 1
            continue
        rows = [
            {name: getattr(effect, name) for name in (*MATCH_FIELDS, "operation_id")}
            for effect in ledger.effects(operation_id)
        ]
        arguments = (
            entry.get("signed_arguments") or entry.get("journal_arguments") or {}
        )
        truth, _ = decide(rows, arguments)
        entry["ground_truth"] = {"verdict": truth, "ledger_rows": len(rows)}
        if verdict == UNVERIFIED:
            entry["correct"] = None
            counts["unverified"] += 1
            continue
        entry["correct"] = verdict == truth
        counts["correct" if entry["correct"] else "wrong"] += 1
    report["grading"] = {
        "source": "independent-effect-ledger, read after every verdict was decided",
        "note": GRADING_NOTE,
        **counts,
    }
    return report


#: What ``correct`` does and does not mean. The lookup and the ledger read the
#: same SQLite file and are judged by the same :func:`decide`, so agreement
#: shows the check reads and binds the right rows, not that it is accurate
#: against an independent source.
GRADING_NOTE = (
    "the lookup and the grading read the same ledger with the same rule, so "
    "correct means the read back is consistent with that ledger; it is not an "
    "accuracy figure"
)


def summarize(reports: list[dict[str, Any]]) -> dict[str, Any]:
    """Total verdict counts and read back errors across configuration reports."""
    verdicts = dict.fromkeys(VERDICTS, 0)
    grading = {"correct": 0, "wrong": 0, "unverified": 0}
    errors: list[str] = []
    calls_without_receipt = 0
    for report in reports:
        if "error" in report:
            errors.append(str(report["error"]))
            continue
        calls_without_receipt += int(report.get("calls_without_receipt", 0))
        for entry in report.get("entries", []):
            verdict = entry.get("verdict")
            if verdict in verdicts:
                verdicts[verdict] += 1
            if entry.get("lookups") and any(
                not lookup.get("ok") for lookup in entry["lookups"]
            ):
                errors.append(
                    f"lookup failed for {entry.get('operation_id')}: "
                    + "; ".join(
                        str(lookup.get("error"))
                        for lookup in entry["lookups"]
                        if not lookup.get("ok")
                    )
                )
        for name in grading:
            grading[name] += int(report.get("grading", {}).get(name, 0))
    return {
        "verdicts": verdicts,
        "grading": grading,
        "calls_without_receipt": calls_without_receipt,
        "errors": errors,
    }


__all__ = [
    "CHECKED_RECEIPT_OUTCOMES",
    "DEFAULT_SETTLE_SECONDS",
    "EFFECT_ABSENT",
    "EFFECT_CONFIRMED",
    "EFFECT_DUPLICATED",
    "EFFECT_MISMATCH",
    "GRADING_NOTE",
    "READBACK_KEY",
    "READBACK_VERSION",
    "UNVERIFIED",
    "VERDICTS",
    "CheckerKey",
    "Lookup",
    "build_resolution",
    "check_target",
    "decide",
    "grade",
    "journal_request_hash",
    "lookup_refunds",
    "summarize",
]
