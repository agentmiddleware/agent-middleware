"""Adversarial tests for the Tier-2 receiver co-signed receipt prototype.

Cases map to evidence roadmap §2.2:
(a) a gateway that fabricates an effect fails verification;
(b) a genuine receiver statement attached to a different request key fails;
(c) an absent receiver statement is surfaced as ``absent``, never a pass;
(d) a legitimate gateway+receiver pair passes every axis — per axis, with
    no collapsed overall verdict anywhere in the report;
(e) a receiver statement present with its signature stripped reports
    presence ``present`` and fails the receiver-signature axis;
(f) relabelling a signer (key ID) after signing fails the gateway
    counter-signature axis — the pair payload binds the key IDs;
(g) a receipt signed by one key in both roles (hand-built; the builder
    refuses) fails the receiver axis on signer independence, even though
    every signature verifies cryptographically.
"""

from __future__ import annotations

import base64

import pytest

from app.evidence.cosigned_receipts import (
    AxisStatus,
    CoSignedReceipt,
    EffectStatus,
    GatewayDecisionStatement,
    ReceiverOutcomeStatement,
    build_cosigned_receipt,
    generate_signing_key,
    public_key_b64,
    verify_cosigned_receipt,
)
from app.services.signing_keys import canonical_json

GATEWAY_KEY = generate_signing_key()
RECEIVER_KEY = generate_signing_key()
TS = "2026-12-14T00:00:00+00:00"


def _gateway(**overrides) -> GatewayDecisionStatement:
    base = dict(
        tool="stripe.charge",
        request_key_hash="sha256:key-1",
        provider="stripe",
        provider_object_id="ch_123",
        amount="1.00",
        decision="allow",
        gateway_receipt_hash="sha256:receipt-1",
        timestamp=TS,
    )
    base.update(overrides)
    return GatewayDecisionStatement(**base)


def _receiver(**overrides) -> ReceiverOutcomeStatement:
    base = dict(
        tool="stripe.charge",
        request_key_hash="sha256:key-1",
        provider="stripe",
        provider_object_id="ch_123",
        amount="1.00",
        effect_status=EffectStatus.COMMITTED,
        timestamp=TS,
    )
    base.update(overrides)
    return ReceiverOutcomeStatement(**base)


def _pair(gateway=None, receiver=None):
    return build_cosigned_receipt(
        gateway_statement=gateway or _gateway(),
        gateway_private_key=GATEWAY_KEY,
        gateway_key_id="gw-key-1",
        receiver_statement=receiver if receiver is not None else _receiver(),
        receiver_private_key=RECEIVER_KEY,
        receiver_key_id="rcv-key-1",
    )


def _verify(receipt):
    return verify_cosigned_receipt(
        receipt,
        gateway_public_key_b64=public_key_b64(GATEWAY_KEY),
        receiver_public_key_b64=public_key_b64(RECEIVER_KEY),
    )


def test_legitimate_pair_passes_every_axis():
    report = _verify(_pair())
    assert report.gateway_signature.status is AxisStatus.PASS
    assert report.receiver_signature.status is AxisStatus.PASS
    assert report.gateway_counter_signature.status is AxisStatus.PASS
    assert report.agreement_request_key_hash.status is AxisStatus.PASS
    assert report.agreement_amount.status is AxisStatus.PASS
    assert report.agreement_provider_object_id.status is AxisStatus.PASS
    assert report.receiver_statement_presence == "present"
    # The report carries the claim boundary and no collapsed verdict.
    assert "does not establish that the action was safe" in report.note
    assert not hasattr(report, "valid")
    assert not hasattr(report, "passed")
    assert not hasattr(report, "ok")


def test_gateway_fabricated_effect_fails_on_receiver_disagreement():
    # (a) The gateway claims a charge the receiver never made: the genuine
    # receiver statement says not_committed, with no provider object.
    receipt = _pair(
        receiver=_receiver(
            provider_object_id=None,
            amount=None,
            effect_status=EffectStatus.NOT_COMMITTED,
        )
    )
    report = _verify(receipt)
    # Both signatures are genuine — fabrication is caught by disagreement,
    # which is exactly the axis Tier 0 cannot provide.
    assert report.gateway_signature.status is AxisStatus.PASS
    assert report.receiver_signature.status is AxisStatus.PASS
    assert report.agreement_provider_object_id.status is AxisStatus.FAIL
    assert report.agreement_amount.status is AxisStatus.FAIL


def test_gateway_fabricated_effect_without_receiver_statement_is_absent():
    # (a, suppression variant) The gateway claims an effect and attaches no
    # receiver statement at all.
    receipt = build_cosigned_receipt(
        gateway_statement=_gateway(),
        gateway_private_key=GATEWAY_KEY,
        gateway_key_id="gw-key-1",
    )
    report = _verify(receipt)
    assert report.receiver_statement_presence == "absent"
    assert report.receiver_signature.status is AxisStatus.ABSENT
    assert report.agreement_amount.status is AxisStatus.NOT_CHECKED


def test_receiver_statement_for_a_different_request_key_fails():
    # (b) A genuine, correctly signed receiver statement — for another key.
    receipt = _pair(receiver=_receiver(request_key_hash="sha256:key-2"))
    report = _verify(receipt)
    assert report.receiver_signature.status is AxisStatus.PASS
    assert report.agreement_request_key_hash.status is AxisStatus.FAIL


def test_absent_receiver_statement_is_first_class_not_a_pass():
    # (c) Presence is data on the receipt itself, and the verifier surfaces
    # it instead of silently treating the receipt as Tier 0.
    receipt = build_cosigned_receipt(
        gateway_statement=_gateway(),
        gateway_private_key=GATEWAY_KEY,
        gateway_key_id="gw-key-1",
    )
    assert receipt.receiver_statement_presence == "absent"
    assert receipt.to_dict()["receiver_statement_presence"] == "absent"
    report = _verify(receipt)
    assert report.receiver_signature.status is AxisStatus.ABSENT
    assert report.gateway_signature.status is AxisStatus.PASS


def test_tampered_gateway_statement_fails_gateway_axis():
    receipt = _pair()
    receipt.gateway_statement = _gateway(amount="999.00")
    report = _verify(receipt)
    assert report.gateway_signature.status is AxisStatus.FAIL
    assert report.gateway_counter_signature.status is AxisStatus.FAIL
    assert report.agreement_amount.status is AxisStatus.FAIL


def test_same_key_for_gateway_and_receiver_is_rejected():
    with pytest.raises(ValueError, match="different keys"):
        build_cosigned_receipt(
            gateway_statement=_gateway(),
            gateway_private_key=GATEWAY_KEY,
            gateway_key_id="gw-key-1",
            receiver_statement=_receiver(),
            receiver_private_key=GATEWAY_KEY,
            receiver_key_id="gw-key-1",
        )


def test_receiver_statement_present_but_unsigned_fails_receiver_axis():
    # (e) Stripped-signature variant of (c): a receiver statement WAS
    # issued, but its signature is missing (stripped in transit/storage).
    # Presence must stay "present" — the statement exists — and the
    # receiver axis must FAIL naming the missing signature, not collapse
    # into the absent case (which would also skip the agreement axes).
    receipt = _pair()
    receipt.receiver_signature = None
    report = _verify(receipt)
    assert report.receiver_statement_presence == "present"
    assert report.receiver_signature.status is AxisStatus.FAIL
    assert "signature" in report.receiver_signature.detail
    assert "missing" in report.receiver_signature.detail
    # The statement itself is still comparable: the agreement axes are
    # computed from it, not skipped as not_checked.
    assert report.agreement_request_key_hash.status is AxisStatus.PASS
    assert report.agreement_amount.status is AxisStatus.PASS
    assert report.agreement_provider_object_id.status is AxisStatus.PASS
    # The gateway side is untouched by the strip: the counter-signature
    # covers the statement pair, not the receiver signature.
    assert report.gateway_signature.status is AxisStatus.PASS
    assert report.gateway_counter_signature.status is AxisStatus.PASS


def test_tampered_gateway_key_id_fails_counter_signature_axis():
    # (f) The envelope's key IDs are bound by the gateway
    # counter-signature: relabelling the gateway signer after signing
    # must fail the counter-signature axis. The gateway statement
    # signature never covered the envelope labels, so it still passes —
    # the pair payload is what binds them.
    receipt = _pair()
    receipt.gateway_key_id = "gw-key-attacker"
    report = _verify(receipt)
    assert report.gateway_counter_signature.status is AxisStatus.FAIL
    assert report.gateway_signature.status is AxisStatus.PASS
    assert report.receiver_signature.status is AxisStatus.PASS


def test_tampered_receiver_key_id_fails_counter_signature_axis():
    # (f, receiver side) The same binding covers the receiver's label.
    receipt = _pair()
    receipt.receiver_key_id = "rcv-key-attacker"
    report = _verify(receipt)
    assert report.gateway_counter_signature.status is AxisStatus.FAIL
    assert report.receiver_signature.status is AxisStatus.PASS


def _hand_built_same_key_receipt() -> CoSignedReceipt:
    """A receipt signed by ONE key in both roles, assembled by hand.

    build_cosigned_receipt refuses to build this; a foreign or legacy
    builder might not. The verifier is the last line of defence.
    """

    def sign(payload) -> str:
        return base64.b64encode(
            GATEWAY_KEY.sign(canonical_json(payload).encode())
        ).decode()

    gateway = _gateway()
    receiver = _receiver()
    receipt = CoSignedReceipt(
        gateway_statement=gateway,
        gateway_signature=sign(gateway.to_dict()),
        gateway_key_id="gw-key-1",
        receiver_statement=receiver,
        receiver_signature=sign(receiver.to_dict()),
        receiver_key_id="gw-key-1",
        pair_signature="",
    )
    receipt.pair_signature = sign(receipt.pair_payload())
    return receipt


def test_verifier_fails_receiver_axis_when_both_roles_share_one_key():
    # (g) Every signature on this receipt verifies cryptographically.
    # The failure must come from signer independence: the receiver axis
    # must not PASS when the "receiver" key is the gateway's own key,
    # because then the effect is attested by the gateway alone whatever
    # the envelope claims.
    receipt = _hand_built_same_key_receipt()
    report = verify_cosigned_receipt(
        receipt,
        gateway_public_key_b64=public_key_b64(GATEWAY_KEY),
        receiver_public_key_b64=public_key_b64(GATEWAY_KEY),
    )
    assert report.gateway_signature.status is AxisStatus.PASS
    assert report.gateway_counter_signature.status is AxisStatus.PASS
    assert report.receiver_signature.status is AxisStatus.FAIL
    assert "independence" in report.receiver_signature.detail


def test_allow_with_not_committed_effect_fails_effect_status_axis():
    # (h) The probe from the independent second-opinion review: the
    # gateway allowed the call, every shared field agrees, both
    # signatures are genuine — but the receiver attests the effect did
    # NOT commit. The receipt exists to attest the effect; this must
    # not produce an all-PASS report, and the attested outcome must be
    # visible in the report itself.
    receipt = _pair(receiver=_receiver(effect_status=EffectStatus.NOT_COMMITTED))
    report = _verify(receipt)
    assert report.gateway_signature.status is AxisStatus.PASS
    assert report.receiver_signature.status is AxisStatus.PASS
    assert report.agreement_amount.status is AxisStatus.PASS
    assert report.agreement_effect_status.status is AxisStatus.FAIL
    assert "allow" in report.agreement_effect_status.detail
    assert "not_committed" in report.agreement_effect_status.detail
    data = report.to_dict()
    assert data["gateway_decision"] == "allow"
    assert data["receiver_effect_status"] == "not_committed"
    assert data["agreement_effect_status"]["status"] == "fail"


def test_allow_with_committed_effect_passes_effect_status_axis():
    report = _verify(_pair())
    assert report.agreement_effect_status.status is AxisStatus.PASS
    data = report.to_dict()
    assert data["gateway_decision"] == "allow"
    assert data["receiver_effect_status"] == "committed"


def test_deny_with_not_committed_effect_passes_effect_status_axis():
    # A denied call whose receiver attests nothing committed is the
    # consistent denial pair: the gateway refused, no effect happened.
    receipt = _pair(
        gateway=_gateway(decision="deny"),
        receiver=_receiver(
            provider_object_id=None,
            amount=None,
            effect_status=EffectStatus.NOT_COMMITTED,
        ),
    )
    report = _verify(receipt)
    assert report.agreement_effect_status.status is AxisStatus.PASS


def test_deny_with_committed_effect_fails_effect_status_axis():
    # The mirror image: the gateway says it denied the call, the
    # receiver says the effect committed anyway. That disagreement is
    # the most alarming one this verifier can surface.
    receipt = _pair(gateway=_gateway(decision="deny"))
    report = _verify(receipt)
    assert report.agreement_effect_status.status is AxisStatus.FAIL


def test_allow_with_unknown_effect_fails_effect_status_axis():
    # UNKNOWN is not COMMITTED: an allow whose receiver cannot say the
    # effect committed is not a consistent pair.
    receipt = _pair(receiver=_receiver(effect_status=EffectStatus.UNKNOWN))
    report = _verify(receipt)
    assert report.agreement_effect_status.status is AxisStatus.FAIL


def test_absent_receiver_leaves_effect_status_not_checked():
    receipt = build_cosigned_receipt(
        gateway_statement=_gateway(),
        gateway_private_key=GATEWAY_KEY,
        gateway_key_id="gw-key-1",
    )
    report = _verify(receipt)
    assert report.agreement_effect_status.status is AxisStatus.NOT_CHECKED
    data = report.to_dict()
    assert data["gateway_decision"] == "allow"
    assert data["receiver_effect_status"] is None


def test_both_absent_amount_is_not_checked_not_pass():
    # (i) Neither statement carries an amount: there is nothing to
    # agree on, so the axis must not claim agreement. (Previously this
    # returned PASS "amount agrees across statements" — a vacuous pass
    # indistinguishable from a real one.)
    receipt = _pair(
        gateway=_gateway(amount=None),
        receiver=_receiver(amount=None),
    )
    report = _verify(receipt)
    assert report.agreement_amount.status is AxisStatus.NOT_CHECKED
    assert "neither" in report.agreement_amount.detail


def test_both_absent_provider_object_id_is_not_checked_not_pass():
    # (i, provider side) Same vacuity on the provider object ID axis.
    receipt = _pair(
        gateway=_gateway(provider_object_id=None),
        receiver=_receiver(provider_object_id=None),
    )
    report = _verify(receipt)
    assert report.agreement_provider_object_id.status is AxisStatus.NOT_CHECKED
    assert "neither" in report.agreement_provider_object_id.detail
