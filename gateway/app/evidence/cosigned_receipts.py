"""Receiver co-signed receipts: Tier 2 prototype (evidence roadmap §2.2).

A Tier-0 receipt is signed by the gateway alone: it attests what the
gateway decided, and nothing more. Tier 2 adds signer independence for the
*effect* statement: the called service (the receiver) signs its own outcome
statement with a key the gateway/operator does not hold, and the gateway
counter-signs the pair.

The verifier is deliberately axis-based. It reports each check separately,
gateway signature, receiver signature, and cross-statement agreement on the
request-key hash, the amount, the provider object ID, and the effect status
against the gateway's decision, and it never collapses them into a single
pass/fail verdict. A verified pair supports
only a procedural claim: *this gateway decided this, this receiver attested
this outcome.* It does not, at any tier, establish that the action was safe
or correct (the evidence-safety gap), and nothing in this module renders
such a verdict.

Signing reuses the gateway's existing canonicalization
(:func:`app.services.signing_keys.canonical_json` /
:func:`app.services.signing_keys.sha256_hex`) and plain Ed25519, matching
the stored-signature convention of existing receipts. This prototype signs
with in-process keys; production key custody (separate service environments
per signer) is a deployment property, not something code can assert.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app.services.signing_keys import canonical_json, sha256_hex

ALG = "Ed25519"

#: Rendered verbatim in every verification report.
CLAIM_BOUNDARY_NOTE = (
    "Verification reports procedural validity and attribution per signer "
    "only: which gateway decided, which receiver attested, and whether the "
    "two statements agree. It does not establish that the action was safe, "
    "correct, or that its downstream effect was as intended."
)


class EffectStatus(str, Enum):
    COMMITTED = "committed"
    NOT_COMMITTED = "not_committed"
    UNKNOWN = "unknown"


class AxisStatus(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    ABSENT = "absent"
    NOT_CHECKED = "not_checked"


def generate_signing_key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.generate()


def public_key_b64(private_key: Ed25519PrivateKey) -> str:
    raw = private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return base64.b64encode(raw).decode()


def _sign(private_key: Ed25519PrivateKey, payload: dict[str, Any]) -> str:
    message = canonical_json(payload).encode()
    return base64.b64encode(private_key.sign(message)).decode()


def _verify(public_key_b64_value: str, payload: dict[str, Any], signature: str) -> bool:
    try:
        public_key = Ed25519PublicKey.from_public_bytes(
            base64.b64decode(public_key_b64_value, validate=True)
        )
        public_key.verify(
            base64.b64decode(signature, validate=True),
            canonical_json(payload).encode(),
        )
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


@dataclass(frozen=True)
class ReceiverOutcomeStatement:
    """What the receiving service attests about one governed call."""

    tool: str
    request_key_hash: str
    provider: str
    provider_object_id: str | None
    amount: str | None
    effect_status: EffectStatus
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def to_dict(self) -> dict[str, Any]:
        data = {
            "tool": self.tool,
            "request_key_hash": self.request_key_hash,
            "provider": self.provider,
            "provider_object_id": self.provider_object_id,
            "amount": self.amount,
            "effect_status": self.effect_status.value,
            "timestamp": self.timestamp,
        }
        return data


@dataclass(frozen=True)
class GatewayDecisionStatement:
    """What the gateway attests: its decision and the outcome it linked."""

    tool: str
    request_key_hash: str
    provider: str
    provider_object_id: str | None
    amount: str | None
    decision: str
    gateway_receipt_hash: str
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "request_key_hash": self.request_key_hash,
            "provider": self.provider,
            "provider_object_id": self.provider_object_id,
            "amount": self.amount,
            "decision": self.decision,
            "gateway_receipt_hash": self.gateway_receipt_hash,
            "timestamp": self.timestamp,
        }


@dataclass
class CoSignedReceipt:
    """A gateway statement, an optional receiver statement, and signatures.

    ``receiver_statement_presence`` is a first-class field: ``"absent"`` is
    a surfaced state (the receiver performed, or did not perform, the
    effect but issued no statement), never a silent pass as Tier 0.
    """

    gateway_statement: GatewayDecisionStatement
    gateway_signature: str
    gateway_key_id: str
    receiver_statement: ReceiverOutcomeStatement | None
    receiver_signature: str | None
    receiver_key_id: str | None
    pair_signature: str  # gateway counter-signature over both statement hashes

    @property
    def receiver_statement_presence(self) -> str:
        return "present" if self.receiver_statement is not None else "absent"

    def pair_payload(self) -> dict[str, Any]:
        # The key IDs are part of the counter-signed payload: without
        # them, the envelope's signer labels would be covered by no
        # signature, and a stored receipt could be relabelled with a
        # different signer after the fact without any axis noticing.
        return {
            "gateway_statement_hash": sha256_hex(self.gateway_statement.to_dict()),
            "receiver_statement_hash": (
                sha256_hex(self.receiver_statement.to_dict())
                if self.receiver_statement is not None
                else None
            ),
            "receiver_statement_presence": self.receiver_statement_presence,
            "gateway_key_id": self.gateway_key_id,
            "receiver_key_id": self.receiver_key_id,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "alg": ALG,
            "gateway_statement": self.gateway_statement.to_dict(),
            "gateway_signature": self.gateway_signature,
            "gateway_key_id": self.gateway_key_id,
            "receiver_statement": (
                self.receiver_statement.to_dict()
                if self.receiver_statement is not None
                else None
            ),
            "receiver_signature": self.receiver_signature,
            "receiver_key_id": self.receiver_key_id,
            "receiver_statement_presence": self.receiver_statement_presence,
            "pair_signature": self.pair_signature,
        }


def build_cosigned_receipt(
    *,
    gateway_statement: GatewayDecisionStatement,
    gateway_private_key: Ed25519PrivateKey,
    gateway_key_id: str,
    receiver_statement: ReceiverOutcomeStatement | None = None,
    receiver_private_key: Ed25519PrivateKey | None = None,
    receiver_key_id: str | None = None,
) -> CoSignedReceipt:
    """Assemble a Tier-2 receipt from independently held signing keys.

    The receiver key is a distinct keypair held by the receiving service;
    passing the gateway's key as the receiver key would defeat the tier's
    purpose and is rejected.
    """
    if receiver_statement is not None:
        if receiver_private_key is None or receiver_key_id is None:
            raise ValueError("a receiver statement requires a receiver key")
        if public_key_b64(receiver_private_key) == public_key_b64(gateway_private_key):
            raise ValueError(
                "receiver and gateway signing keys must be different keys: "
                "signer independence is the point of Tier 2"
            )
    gateway_signature = _sign(gateway_private_key, gateway_statement.to_dict())
    receiver_signature = (
        _sign(receiver_private_key, receiver_statement.to_dict())
        if receiver_statement is not None and receiver_private_key is not None
        else None
    )
    receipt = CoSignedReceipt(
        gateway_statement=gateway_statement,
        gateway_signature=gateway_signature,
        gateway_key_id=gateway_key_id,
        receiver_statement=receiver_statement,
        receiver_signature=receiver_signature,
        receiver_key_id=receiver_key_id if receiver_statement is not None else None,
        pair_signature="",
    )
    receipt.pair_signature = _sign(gateway_private_key, receipt.pair_payload())
    return receipt


@dataclass(frozen=True)
class AxisResult:
    status: AxisStatus
    detail: str


@dataclass
class VerificationReport:
    """Per-axis verification outcome. There is intentionally no overall
    pass/fail field: consumers must read the axes."""

    gateway_signature: AxisResult
    receiver_signature: AxisResult
    gateway_counter_signature: AxisResult
    agreement_request_key_hash: AxisResult
    agreement_amount: AxisResult
    agreement_provider_object_id: AxisResult
    agreement_effect_status: AxisResult
    receiver_statement_presence: str
    #: The attested outcome itself, surfaced next to the axes so a
    #: consumer never has to re-open the receipt to see what the two
    #: statements actually said: the gateway's decision, and the
    #: receiver's effect status (``None`` when there is no statement).
    gateway_decision: str = ""
    receiver_effect_status: str | None = None
    note: str = CLAIM_BOUNDARY_NOTE

    def to_dict(self) -> dict[str, Any]:
        def axis(result: AxisResult) -> dict[str, str]:
            return {"status": result.status.value, "detail": result.detail}

        return {
            "gateway_signature": axis(self.gateway_signature),
            "receiver_signature": axis(self.receiver_signature),
            "gateway_counter_signature": axis(self.gateway_counter_signature),
            "agreement_request_key_hash": axis(self.agreement_request_key_hash),
            "agreement_amount": axis(self.agreement_amount),
            "agreement_provider_object_id": axis(self.agreement_provider_object_id),
            "agreement_effect_status": axis(self.agreement_effect_status),
            "receiver_statement_presence": self.receiver_statement_presence,
            "gateway_decision": self.gateway_decision,
            "receiver_effect_status": self.receiver_effect_status,
            "note": self.note,
        }


#: Noun phrases for the both-absent agreement detail, per axis label.
_ABSENT_NOUNS = {
    "amount": "an amount",
    "provider_object_id": "a provider object id",
    "request_key_hash": "a request key hash",
}


def _agreement(gateway_value: Any, receiver_value: Any, label: str) -> AxisResult:
    if gateway_value is None and receiver_value is None:
        # Both statements omit the field: there is nothing to agree on.
        # PASS here would be vacuous, indistinguishable from a real
        # agreement, so the axis is NOT_CHECKED, not passed.
        noun = _ABSENT_NOUNS.get(label, f"a {label}")
        return AxisResult(
            AxisStatus.NOT_CHECKED,
            f"neither statement carries {noun}; agreement cannot be checked",
        )
    if gateway_value == receiver_value:
        return AxisResult(AxisStatus.PASS, f"{label} agrees across statements")
    return AxisResult(
        AxisStatus.FAIL,
        f"{label} differs: gateway states {gateway_value!r}, "
        f"receiver states {receiver_value!r}",
    )


def _effect_status_agreement(decision: str, effect_status: EffectStatus) -> AxisResult:
    """Consistency between the gateway's decision and the attested effect.

    The gateway statement's ``decision`` is a free-form string; the only
    value that authorizes an effect is ``"allow"`` (the value the gateway
    writes for an allowed invoke, mirroring ``Decision.ALLOW`` in the
    permit decision log). Every other decision, ``deny``,
    ``fail_closed``, anything else, authorizes no effect, so the only
    consistent receiver attestation is NOT_COMMITTED. UNKNOWN is
    consistent with neither: it is not evidence an allowed effect
    committed, and it is not evidence a denied one did not.
    """
    if decision == "allow":
        consistent = effect_status is EffectStatus.COMMITTED
        expectation = "an allowed call must end committed"
    else:
        consistent = effect_status is EffectStatus.NOT_COMMITTED
        expectation = "a call the gateway did not allow must not commit"
    if consistent:
        return AxisResult(
            AxisStatus.PASS,
            f"gateway decision {decision!r} is consistent with receiver "
            f"effect_status {effect_status.value!r}",
        )
    return AxisResult(
        AxisStatus.FAIL,
        f"gateway decision {decision!r} contradicts receiver "
        f"effect_status {effect_status.value!r}: {expectation}",
    )


def verify_cosigned_receipt(
    receipt: CoSignedReceipt,
    *,
    gateway_public_key_b64: str,
    receiver_public_key_b64: str | None,
) -> VerificationReport:
    """Verify a Tier-2 receipt offline, one axis at a time.

    A gateway that fabricates an effect fails here in one of three ways:
    the receiver statement is absent (surfaced, not passed); a genuine
    receiver statement disagrees with the gateway's on the key hash, the
    amount, or the provider object ID; or the receiver's effect status
    contradicts the gateway's decision, an allowed call the receiver
    says never committed, or a call the gateway says it did not allow
    whose effect committed anyway.
    """
    gateway_ok = _verify(
        gateway_public_key_b64,
        receipt.gateway_statement.to_dict(),
        receipt.gateway_signature,
    )
    gateway_axis = AxisResult(
        AxisStatus.PASS if gateway_ok else AxisStatus.FAIL,
        "gateway signature verifies against the gateway statement"
        if gateway_ok
        else "gateway signature does not verify",
    )
    pair_ok = _verify(
        gateway_public_key_b64, receipt.pair_payload(), receipt.pair_signature
    )
    pair_axis = AxisResult(
        AxisStatus.PASS if pair_ok else AxisStatus.FAIL,
        "gateway counter-signature covers this exact statement pair"
        if pair_ok
        else "gateway counter-signature does not cover this statement pair",
    )

    if receipt.receiver_statement is None:
        absent = AxisResult(
            AxisStatus.ABSENT,
            "no receiver statement was issued; the effect is attested by "
            "the gateway alone (Tier 0 strength for the effect statement)",
        )
        not_checked = AxisResult(
            AxisStatus.NOT_CHECKED,
            "no receiver statement to compare against",
        )
        return VerificationReport(
            gateway_signature=gateway_axis,
            receiver_signature=absent,
            gateway_counter_signature=pair_axis,
            agreement_request_key_hash=not_checked,
            agreement_amount=not_checked,
            agreement_provider_object_id=not_checked,
            agreement_effect_status=not_checked,
            receiver_statement_presence="absent",
            gateway_decision=receipt.gateway_statement.decision,
            receiver_effect_status=None,
        )

    if receipt.receiver_signature is None:
        # The statement exists, so presence stays "present" (matching the
        # receipt's own receiver_statement_presence); what failed is the
        # signature axis. An unsigned statement attests nothing, and the
        # agreement axes below are still computed from the statement.
        receiver_axis = AxisResult(
            AxisStatus.FAIL,
            "receiver statement is present but the receiver signature is "
            "missing; an unsigned statement attests nothing",
        )
    elif (
        receiver_public_key_b64 is not None
        and receiver_public_key_b64 == gateway_public_key_b64
    ):
        # Signer independence is the tier's whole point, and the builder
        # enforces it (build_cosigned_receipt rejects equal keys), the
        # verifier must not be weaker than the builder. A receipt from a
        # foreign or legacy builder, signed by one key in both roles,
        # would otherwise report the receiver axis as a genuine pass
        # because the signature does verify cryptographically. The axis
        # FAILs instead: it is the receiver-signature axis that asserts
        # independent attestation, so that is where non-independence is
        # reported. The gateway axes are unaffected, the gateway really
        # did sign, and the agreement axes below are still computed.
        receiver_axis = AxisResult(
            AxisStatus.FAIL,
            "receiver public key is identical to the gateway public key: "
            "signer independence is not established: Tier 2 requires the "
            "receiver to attest with a key the gateway does not hold",
        )
    elif receiver_public_key_b64 is None:
        receiver_axis = AxisResult(
            AxisStatus.NOT_CHECKED,
            "no receiver public key supplied to the verifier",
        )
    else:
        receiver_ok = _verify(
            receiver_public_key_b64,
            receipt.receiver_statement.to_dict(),
            receipt.receiver_signature,
        )
        receiver_axis = AxisResult(
            AxisStatus.PASS if receiver_ok else AxisStatus.FAIL,
            "receiver signature verifies against the receiver statement"
            if receiver_ok
            else "receiver signature does not verify",
        )

    gateway = receipt.gateway_statement
    receiver = receipt.receiver_statement
    return VerificationReport(
        gateway_signature=gateway_axis,
        receiver_signature=receiver_axis,
        gateway_counter_signature=pair_axis,
        agreement_request_key_hash=_agreement(
            gateway.request_key_hash, receiver.request_key_hash, "request_key_hash"
        ),
        agreement_amount=_agreement(gateway.amount, receiver.amount, "amount"),
        agreement_provider_object_id=_agreement(
            gateway.provider_object_id,
            receiver.provider_object_id,
            "provider_object_id",
        ),
        agreement_effect_status=_effect_status_agreement(
            gateway.decision, receiver.effect_status
        ),
        receiver_statement_presence="present",
        gateway_decision=gateway.decision,
        receiver_effect_status=receiver.effect_status.value,
    )
