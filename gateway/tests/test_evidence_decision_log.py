"""Tests for the Phase 0 permit decision log (evidence roadmap §Phase 0.1)."""

from __future__ import annotations

import pytest

from app.evidence.decision_log import (
    ChargeState,
    Decision,
    InMemoryDecisionLog,
    JsonlDecisionLog,
    PermitDecisionRecord,
    RetryDirective,
    rollup_decisions,
)


def _record(**overrides) -> PermitDecisionRecord:
    base = dict(
        permit_id="permit-1",
        tool="stripe.charge",
        request_key_hash="sha256:abc",
        decision=Decision.ALLOW,
        reason_code="permit.allowed",
        charge_state=ChargeState.CHARGED,
        retry=RetryDirective.SAME_KEY,
        spend_before="0",
        spend_after="1",
        permit_expiry="2026-12-25T00:00:00+00:00",
        payload_hash="sha256:payload",
        trace_id="trace-1",
        timestamp="2026-12-14T00:00:00+00:00",
    )
    base.update(overrides)
    return PermitDecisionRecord(**base)


def test_rollup_counts_by_decision_and_reason_code():
    log = InMemoryDecisionLog()
    log.append(_record())
    log.append(
        _record(
            decision=Decision.DENY,
            reason_code="permit.expired",
            charge_state=ChargeState.NOT_CHARGED,
            retry=RetryDirective.NEVER,
        )
    )
    log.append(
        _record(
            decision=Decision.DENY,
            reason_code="permit.expired",
            charge_state=ChargeState.NOT_CHARGED,
            retry=RetryDirective.NEVER,
            replayed=True,
        )
    )
    rollup = rollup_decisions(log.records())
    assert rollup["total"] == 3
    assert rollup["by_decision"] == {"allow": 1, "deny": 2}
    assert rollup["by_reason_code"] == {"permit.allowed": 1, "permit.expired": 2}
    assert rollup["by_charge_state"] == {"charged": 1, "not_charged": 2}
    assert rollup["replays"] == 1


def test_delivery_uncertain_is_distinguishable_from_retryable_denials():
    uncertain = _record(
        decision=Decision.FAIL_CLOSED,
        reason_code="outcome.delivery_uncertain",
        charge_state=ChargeState.CHARGE_RETAINED,
        retry=RetryDirective.NEVER,
    )
    retryable = _record(
        decision=Decision.DENY,
        reason_code="idem.in_progress",
        charge_state=ChargeState.NOT_CHARGED,
        retry=RetryDirective.SAME_KEY,
    )
    # Same broad family (a non-allow outcome), opposite handling — and the
    # fields alone carry the difference, no transport code involved.
    assert uncertain.is_delivery_uncertain is True
    assert retryable.is_delivery_uncertain is False
    assert uncertain.retry is RetryDirective.NEVER
    assert retryable.retry is RetryDirective.SAME_KEY
    assert uncertain.charge_state is ChargeState.CHARGE_RETAINED
    assert retryable.charge_state is ChargeState.NOT_CHARGED
    rollup = rollup_decisions([uncertain, retryable])
    assert rollup["delivery_uncertain"] == 1


@pytest.mark.parametrize(
    ("charge_state", "retry"),
    [
        # Each of the first two cases violates exactly ONE
        # delivery_uncertain constraint, so dropping either check in
        # __post_init__ turns exactly one case green. (The previous
        # version of this test violated both at once, so either check
        # could be deleted without the test noticing.)
        (ChargeState.CHARGE_RETAINED, RetryDirective.SAME_KEY),
        (ChargeState.CHARGED, RetryDirective.NEVER),
        # Both constraints violated at once (the original case).
        (ChargeState.CHARGED, RetryDirective.SAME_KEY),
    ],
)
def test_delivery_uncertain_rejects_retryable_semantics(charge_state, retry):
    with pytest.raises(ValueError, match="delivery_uncertain"):
        _record(
            decision=Decision.FAIL_CLOSED,
            reason_code="outcome.delivery_uncertain",
            charge_state=charge_state,
            retry=retry,
        )


def test_reason_code_must_be_namespaced():
    with pytest.raises(ValueError, match="namespaced"):
        _record(reason_code="permit_expired")


def test_reason_code_with_trailing_newline_is_rejected():
    # A $-anchored re.match accepts a trailing newline ($ matches just
    # before it), so "permit.allowed\n" would pass validation while
    # failing exact comparisons such as is_delivery_uncertain. The code
    # must match the whole string, not a prefix of it.
    with pytest.raises(ValueError, match="namespaced"):
        _record(reason_code="permit.allowed\n")


def test_jsonl_round_trip(tmp_path):
    path = tmp_path / "decisions.jsonl"
    log = JsonlDecisionLog(path)
    log.append(_record())
    log.append(
        _record(
            decision=Decision.FAIL_CLOSED,
            reason_code="outcome.delivery_uncertain",
            charge_state=ChargeState.CHARGE_RETAINED,
            retry=RetryDirective.NEVER,
        )
    )
    loaded = JsonlDecisionLog(path).records()
    assert len(loaded) == 2
    assert loaded[0].reason_code == "permit.allowed"
    assert loaded[1].is_delivery_uncertain is True
    assert loaded[1].trace_id == "trace-1"


def test_from_dict_rejects_non_boolean_replayed():
    # Hand-edited JSONL is an expected input for a measurement log, and
    # bool("false") is True: a loose coercion here silently flips a
    # measured field and inflates the replay count in the roll-up.
    data = _record().to_dict()
    data["replayed"] = "false"
    with pytest.raises(ValueError, match="replayed"):
        PermitDecisionRecord.from_dict(data)
    data["replayed"] = "true"
    with pytest.raises(ValueError, match="replayed"):
        PermitDecisionRecord.from_dict(data)
    data["replayed"] = 1
    with pytest.raises(ValueError, match="replayed"):
        PermitDecisionRecord.from_dict(data)


@pytest.mark.parametrize(("value", "expected"), [(True, True), (False, False)])
def test_from_dict_parses_boolean_replayed_faithfully(value, expected):
    data = _record(replayed=value).to_dict()
    assert PermitDecisionRecord.from_dict(data).replayed is expected


def test_from_dict_missing_replayed_defaults_to_false():
    data = _record().to_dict()
    del data["replayed"]
    assert PermitDecisionRecord.from_dict(data).replayed is False
