"""Tests for Tier-1 provider-truth reconciliation (evidence roadmap Phase 0.3).

Grading is from the two systems of record only — gateway ledger entries in,
provider read-back records in, per-entry verdicts out. The adversarial cases
are the point: a provider that mis-reports amounts (the Token Budgets A7
shape), a gateway that claims a charge the provider never saw, and a
provider that cannot be read at all must each surface as data, never as a
silent match.
"""

from __future__ import annotations

from decimal import Decimal, Inexact, getcontext

import pytest

from app.evidence.reconciliation import (
    ChargeState,
    FakeProvider,
    GatewayLedgerEntry,
    ProviderChargeRecord,
    ProviderChargeStatus,
    Verdict,
    reconcile_entries,
    run_reconciliation,
)


def _gateway(
    key_hash: str,
    object_id: str | None,
    amount: str,
    *,
    provider: str = "stripe",
    charge_state: ChargeState = ChargeState.CHARGED,
) -> GatewayLedgerEntry:
    return GatewayLedgerEntry(
        request_key_hash=key_hash,
        tool="payments.charge",
        provider=provider,
        amount=amount,
        charge_state=charge_state,
        provider_object_id=object_id,
    )


def _provider_record(
    object_id: str,
    amount: str,
    *,
    provider: str = "stripe",
    status: ProviderChargeStatus = ProviderChargeStatus.CHARGED,
) -> ProviderChargeRecord:
    return ProviderChargeRecord(
        provider=provider,
        provider_object_id=object_id,
        amount=amount,
        status=status,
    )


def test_honest_books_all_matched():
    entries = [
        _gateway("rk-hash-1", "pi_1", "10.00"),
        _gateway("rk-hash-2", "pi_2", "2.50"),
    ]
    records = [
        _provider_record("pi_1", "10.00"),
        _provider_record("pi_2", "2.5"),  # same amount, other spelling
    ]
    report = reconcile_entries(entries, records)
    assert [v.verdict for v in report.verdicts] == [Verdict.MATCHED, Verdict.MATCHED]
    rollup = report.rollup()
    assert rollup["by_verdict"] == {"matched": 2}
    assert rollup["total_verdicts"] == 2


def test_provider_underreporting_by_2x_flags_every_entry():
    """Token Budgets A7 shape: the provider reports half the true amounts.

    Every affected entry must come back amount_mismatch; none may be
    silently matched, and the roll-up must show zero matches.
    """
    entries = [
        _gateway("rk-hash-1", "pi_1", "10.00"),
        _gateway("rk-hash-2", "pi_2", "4.00"),
        _gateway("rk-hash-3", "pi_3", "1.00"),
    ]
    provider = FakeProvider(
        "stripe",
        [
            _provider_record("pi_1", "10.00"),
            _provider_record("pi_2", "4.00"),
            _provider_record("pi_3", "1.00"),
        ],
        amount_scale="0.5",
    )
    report = run_reconciliation(entries, [provider])
    assert [v.verdict for v in report.verdicts] == [Verdict.AMOUNT_MISMATCH] * 3
    assert report.rollup()["by_verdict"] == {"amount_mismatch": 3}
    assert report.verdicts_for(Verdict.MATCHED) == []
    first = report.verdicts[0]
    assert first.gateway_amount == "10.00"
    assert first.provider_amount == "5.000"


def test_gateway_charge_provider_never_saw_is_missing_at_provider():
    entries = [_gateway("rk-hash-1", "pi_ghost", "10.00")]
    records = [_provider_record("pi_other", "10.00")]
    report = reconcile_entries(entries, records)
    verdicts = {(v.request_key_hash, v.verdict) for v in report.verdicts}
    assert ("rk-hash-1", Verdict.MISSING_AT_PROVIDER) in verdicts


def test_provider_charge_with_no_gateway_entry_is_missing_at_gateway():
    entries = [_gateway("rk-hash-1", "pi_1", "10.00")]
    records = [
        _provider_record("pi_1", "10.00"),
        _provider_record("pi_orphan", "7.25"),
    ]
    report = reconcile_entries(entries, records)
    orphans = report.verdicts_for(Verdict.MISSING_AT_GATEWAY)
    assert len(orphans) == 1
    assert orphans[0].provider_object_id == "pi_orphan"
    assert orphans[0].request_key_hash is None
    assert report.rollup()["by_verdict"] == {"matched": 1, "missing_at_gateway": 1}


def test_duplicate_provider_record_is_missing_at_gateway():
    """A second provider record under one object id is what a duplicated
    charge looks like in provider books; it must not be consumed silently
    by the single matching gateway entry."""
    entries = [_gateway("rk-hash-1", "pi_1", "10.00")]
    records = [_provider_record("pi_1", "10.00"), _provider_record("pi_1", "10.00")]
    report = reconcile_entries(entries, records)
    assert report.rollup()["by_verdict"] == {"matched": 1, "missing_at_gateway": 1}


def test_unavailable_provider_yields_provider_unknown_not_exception():
    entries = [
        _gateway("rk-hash-1", "pi_1", "10.00"),
        _gateway("rk-hash-2", "ch_1", "3.00", provider="paypal"),
    ]
    down = FakeProvider("stripe", available=False)
    up = FakeProvider("paypal", [_provider_record("ch_1", "3.00", provider="paypal")])
    report = run_reconciliation(entries, [down, up])
    by_key = {v.request_key_hash: v.verdict for v in report.verdicts}
    assert by_key == {
        "rk-hash-1": Verdict.PROVIDER_UNKNOWN,
        "rk-hash-2": Verdict.MATCHED,
    }
    assert report.providers_unavailable == ("stripe",)
    assert report.rollup()["providers_unavailable"] == ["stripe"]


def test_entry_without_provider_object_id_is_provider_unknown():
    entries = [_gateway("rk-hash-1", None, "10.00")]
    records = [_provider_record("pi_1", "10.00")]
    report = reconcile_entries(entries, records)
    assert [v.verdict for v in report.verdicts] == [
        Verdict.PROVIDER_UNKNOWN,
        Verdict.MISSING_AT_GATEWAY,
    ]


def test_provider_record_not_a_committed_charge_is_missing_at_provider():
    entries = [_gateway("rk-hash-1", "pi_1", "10.00")]
    records = [_provider_record("pi_1", "10.00", status=ProviderChargeStatus.FAILED)]
    report = reconcile_entries(entries, records)
    assert [v.verdict for v in report.verdicts] == [Verdict.MISSING_AT_PROVIDER]
    assert "failed" in report.verdicts[0].detail


def test_empty_readback_grades_missing_at_provider_not_unknown():
    """A provider that successfully returns an EMPTY ledger has been read:
    a gateway charge against it is missing_at_provider, not
    provider_unknown. Only a provider that supplied no read-back at all —
    or one whose read-back failed — is unknown."""
    entries = [_gateway("rk-hash-1", "pi_1", "10.00")]
    provider = FakeProvider("stripe", [])
    report = run_reconciliation(entries, [provider])
    assert [v.verdict for v in report.verdicts] == [Verdict.MISSING_AT_PROVIDER]
    assert report.providers_unavailable == ()


def test_non_finite_amounts_are_rejected_at_construction():
    """Decimal accepts "Infinity"/"NaN" spellings, but neither is a charge
    amount: two "Infinity" records would grade matched, and money must
    never be non-finite. Construction must reject them with ValueError."""
    with pytest.raises(ValueError, match="finite"):
        _gateway("rk-hash-1", "pi_1", "Infinity")
    with pytest.raises(ValueError, match="finite"):
        _provider_record("pi_1", "Infinity")
    with pytest.raises(ValueError, match="finite"):
        _provider_record("pi_1", "NaN")


def test_signaling_nan_amount_is_rejected_at_construction():
    """A signaling NaN parses via Decimal but raises InvalidOperation on
    comparison — mid-run, after verdicts have started. It must be rejected
    at construction like every other non-finite amount."""
    with pytest.raises(ValueError, match="finite"):
        _gateway("rk-hash-1", "pi_1", "sNaN")
    with pytest.raises(ValueError, match="finite"):
        _provider_record("pi_1", "sNaN")


def test_non_charge_gateway_entries_are_skipped_not_matched():
    entries = [
        _gateway("rk-hash-1", "pi_1", "10.00"),
        _gateway(
            "rk-hash-2",
            None,
            "10.00",
            charge_state=ChargeState.NOT_CHARGED,
        ),
    ]
    records = [_provider_record("pi_1", "10.00")]
    report = reconcile_entries(entries, records)
    assert [v.verdict for v in report.verdicts] == [Verdict.MATCHED]
    assert report.non_charge_entries_skipped == 1
    assert report.rollup()["non_charge_entries_skipped"] == 1


def test_amount_scaling_is_exact_beyond_default_decimal_precision():
    """Scaling must not round: the default Decimal context has 28
    significant digits, so a 29-digit provider amount scaled by "1" used
    to round to the gateway amount and grade matched although the books
    differ."""
    entries = [_gateway("rk-hash-1", "pi_1", "1")]
    provider = FakeProvider(
        "stripe",
        [_provider_record("pi_1", "1.0000000000000000000000000001")],
        amount_scale="1",
    )
    report = run_reconciliation(entries, [provider])
    assert [v.verdict for v in report.verdicts] == [Verdict.AMOUNT_MISMATCH]
    assert report.verdicts[0].provider_amount == "1.0000000000000000000000000001"


@pytest.mark.parametrize("object_id", ["", "   "])
def test_blank_provider_object_id_is_provider_unknown(object_id):
    """A blank object id joins nothing: like a missing id it must fail
    closed to provider_unknown, never join to a provider record that
    happens to carry the same blank id and grade matched. The committed
    blank-id provider record is left unmatched, so it also surfaces as
    missing_at_gateway."""
    entries = [_gateway("rk-hash-1", object_id, "10.00")]
    records = [_provider_record(object_id, "10.00")]
    report = reconcile_entries(entries, records)
    assert [v.verdict for v in report.verdicts] == [
        Verdict.PROVIDER_UNKNOWN,
        Verdict.MISSING_AT_GATEWAY,
    ]


def test_second_gateway_entry_under_one_object_id_detail():
    """When the provider's single record is consumed by the first of two
    gateway entries under one object id, the second is
    missing_at_provider — but its detail must not claim the provider
    books contain no record with that id; one existed and was already
    paired."""
    entries = [
        _gateway("rk-hash-1", "pi_1", "10.00"),
        _gateway("rk-hash-2", "pi_1", "10.00"),
    ]
    records = [_provider_record("pi_1", "10.00")]
    report = reconcile_entries(entries, records)
    assert [v.verdict for v in report.verdicts] == [
        Verdict.MATCHED,
        Verdict.MISSING_AT_PROVIDER,
    ]
    assert "no unpaired provider record remains" in report.verdicts[1].detail


def test_equal_amount_pairs_allocate_before_order_matters():
    """Within one join key, committed equal-amount pairs are allocated
    first: gateway [10, 20] against provider [20, 10] is two matches,
    not two amount mismatches manufactured by consumption order."""
    entries = [_gateway("rk-hash-1", "pi_1", "10"), _gateway("rk-hash-2", "pi_1", "20")]
    records = [_provider_record("pi_1", "20"), _provider_record("pi_1", "10")]
    report = reconcile_entries(entries, records)
    assert [v.verdict for v in report.verdicts] == [Verdict.MATCHED, Verdict.MATCHED]


def test_pending_record_does_not_shadow_committed_record():
    """A PENDING record ahead of the committed record under one object id
    must not shadow it: the gateway entry pairs with the committed charge
    and matches. The leftover PENDING record is not a committed charge,
    so per the orphan rule it earns no missing_at_gateway verdict."""
    entries = [_gateway("rk-hash-1", "pi_1", "10.00")]
    records = [
        _provider_record("pi_1", "10.00", status=ProviderChargeStatus.PENDING),
        _provider_record("pi_1", "10.00"),
    ]
    report = reconcile_entries(entries, records)
    assert [v.verdict for v in report.verdicts] == [Verdict.MATCHED]


def test_exact_pair_wins_over_earlier_unmatched_entry():
    """Allocation-first also means an exact pair is not stolen by an
    earlier entry under the same key: gateway [10, 20] against a single
    provider record of 20 matches the 20 entry and leaves the 10 entry
    missing_at_provider, rather than amount_mismatch + missing."""
    entries = [_gateway("rk-hash-1", "pi_1", "10"), _gateway("rk-hash-2", "pi_1", "20")]
    records = [_provider_record("pi_1", "20")]
    report = reconcile_entries(entries, records)
    assert [v.verdict for v in report.verdicts] == [
        Verdict.MISSING_AT_PROVIDER,
        Verdict.MATCHED,
    ]


@pytest.mark.parametrize(
    "status", [ProviderChargeStatus.PENDING, ProviderChargeStatus.FAILED]
)
@pytest.mark.parametrize("noncommitted_first", [True, False])
def test_remainder_classification_prefers_committed_candidate(
    status, noncommitted_first
):
    """Remainder classification must not depend on read-back order either.

    Round 3 made exact pairs order-invariant, but when no exact pair
    exists under a key the remainder path popped candidates positionally:
    gateway 10 against [PENDING 10, CHARGED 20] graded
    missing_at_provider + missing_at_gateway, while the reversed order
    graded amount_mismatch only — identical books, different verdicts.
    The committed candidate is the record the provider's books actually
    assert, so classification prefers it in both orders."""
    entries = [_gateway("rk-hash-1", "pi_1", "10")]
    noncommitted = _provider_record("pi_1", "10", status=status)
    committed = _provider_record("pi_1", "20")
    records = (
        [noncommitted, committed] if noncommitted_first else [committed, noncommitted]
    )
    report = reconcile_entries(entries, records)
    assert [v.verdict for v in report.verdicts] == [Verdict.AMOUNT_MISMATCH]
    assert report.verdicts[0].provider_amount == "20"


def test_scaling_underflow_never_grades_matched():
    """A product below the default context's Emin underflowed to exactly
    zero, so a provider amount of 1e-999999 scaled by 1e-999999 graded
    matched against a gateway amount of "0" — the silent-match failure
    exact scaling exists to prevent. The widened exponent range keeps
    the product exact, and it is not zero."""
    entries = [_gateway("rk-hash-1", "pi_1", "0")]
    provider = FakeProvider(
        "stripe",
        [_provider_record("pi_1", "1e-999999")],
        amount_scale="1e-999999",
    )
    report = run_reconciliation(entries, [provider])
    assert [v.verdict for v in report.verdicts] == [Verdict.AMOUNT_MISMATCH]
    assert report.verdicts[0].provider_amount != "0"


def test_scaling_overflow_produces_a_verdict_not_an_exception():
    """A product above the default context's Emax raised decimal.Overflow
    out of fetch_charges, escaping run_reconciliation and killing the run.
    With the exponent range widened to the decimal module's limits the
    product is exact and classifies normally."""
    entries = [_gateway("rk-hash-1", "pi_1", "1")]
    provider = FakeProvider(
        "stripe",
        [_provider_record("pi_1", "1e999999")],
        amount_scale="1e999999",
    )
    report = run_reconciliation(entries, [provider])
    assert [v.verdict for v in report.verdicts] == [Verdict.AMOUNT_MISMATCH]


def test_scaling_beyond_the_representable_range_fails_closed():
    """The widened context still has the decimal module's own limits: a
    product beyond them must fail closed as provider_unknown — never
    raise out of the run, and never round or underflow into a match."""
    from decimal import MAX_EMAX, MIN_EMIN

    entries = [_gateway("rk-hash-1", "pi_1", "1")]
    huge = FakeProvider(
        "stripe",
        [_provider_record("pi_1", f"1e{MAX_EMAX}")],
        amount_scale=f"1e{MAX_EMAX}",
    )
    report = run_reconciliation(entries, [huge])
    assert [v.verdict for v in report.verdicts] == [Verdict.PROVIDER_UNKNOWN]
    assert report.providers_unavailable == ("stripe",)

    entries = [_gateway("rk-hash-1", "pi_1", "0")]
    tiny = FakeProvider(
        "stripe",
        [_provider_record("pi_1", f"1e{MIN_EMIN}")],
        amount_scale=f"1e{MIN_EMIN}",
    )
    report = run_reconciliation(entries, [tiny])
    assert [v.verdict for v in report.verdicts] == [Verdict.PROVIDER_UNKNOWN]
    assert report.providers_unavailable == ("stripe",)


@pytest.mark.parametrize("down_first", [True, False])
def test_unavailable_provider_records_are_not_orphans(down_first):
    """Two read-back objects under one provider name — one raising, one
    returning records: the provider is unavailable, so its gateway
    entries grade provider_unknown, and its committed records must NOT
    also grade missing_at_gateway. That verdict's detail claims no
    gateway entry exists; here one does — the truth is the provider
    could not be read, which provider_unknown already says."""
    entries = [_gateway("rk-hash-1", "pi_1", "10.00")]
    down = FakeProvider("stripe", available=False)
    up = FakeProvider("stripe", [_provider_record("pi_1", "10.00")])
    providers = [down, up] if down_first else [up, down]
    report = run_reconciliation(entries, providers)
    assert [v.verdict for v in report.verdicts] == [Verdict.PROVIDER_UNKNOWN]
    assert report.verdicts_for(Verdict.MISSING_AT_GATEWAY) == []
    assert report.providers_unavailable == ("stripe",)


def test_scaling_verdicts_ignore_ambient_decimal_context_state():
    """Regression (full-suite-only failure): scaling must not inherit
    the ambient Decimal context.

    Decimal flags are sticky and process-global. Any earlier inexact
    Decimal operation under the ambient context leaves its Inexact flag
    set — in the full suite, test_action_invocation.py's oversized-
    transport case does so before this file runs — and the old
    localcontext()-based scaling inherited that flag, so every scaled
    read-back graded provider_unknown instead of its true verdict while
    this file passed standalone. Ambient traps leak through a copy the
    same way, so this test pollutes both and then requires exactly the
    verdicts the unpolluted 2x run produces. The ambient context is
    restored afterwards; the pollution is this test's own doing.
    """
    context = getcontext()
    try:
        Decimal(1) / Decimal(3)  # inexact under the ambient context
        assert context.flags[Inexact] is True
        context.traps[Inexact] = True
        entries = [
            _gateway("rk-hash-1", "pi_1", "10.00"),
            _gateway("rk-hash-2", "pi_2", "4.00"),
            _gateway("rk-hash-3", "pi_3", "1.00"),
        ]
        provider = FakeProvider(
            "stripe",
            [
                _provider_record("pi_1", "10.00"),
                _provider_record("pi_2", "4.00"),
                _provider_record("pi_3", "1.00"),
            ],
            amount_scale="0.5",
        )
        report = run_reconciliation(entries, [provider])
        assert [v.verdict for v in report.verdicts] == [Verdict.AMOUNT_MISMATCH] * 3
        assert report.verdicts[0].provider_amount == "5.000"
    finally:
        context.traps[Inexact] = False
        context.clear_flags()


def test_scaling_moderate_exponent_renders_compactly():
    """A scaled amount with a large exponent must not expand into a
    fixed-point string of zeros.

    Fixed-point rendering spends one character per power of ten, so
    1e100000 scaled by 1e100000 rendered as a 200,001-character string —
    and the string grows linearly with the exponent, without bound.
    The scaled amount now renders scientifically past a fixed-point
    length limit: the same exact value, in a handful of characters.
    On the pre-fix code this test fails on the provider_amount
    assertion (a 200,001-character string of zeros)."""
    entries = [_gateway("rk-hash-1", "pi_1", "1")]
    provider = FakeProvider(
        "stripe",
        [_provider_record("pi_1", "1e100000")],
        amount_scale="1e100000",
    )
    report = run_reconciliation(entries, [provider])
    assert [v.verdict for v in report.verdicts] == [Verdict.AMOUNT_MISMATCH]
    assert report.verdicts[0].provider_amount == "1e+200000"


def test_scaling_huge_exponent_renders_compactly():
    """The extreme of the same defect: 1e20000000 scaled by 1e20000000
    is a perfectly representable exact product (the widened context in
    _exact_product admits it), but its fixed-point form is a
    40,000,001-character string — and a somewhat larger exponent would
    make the allocation raise MemoryError inside fetch_charges,
    escaping run_reconciliation entirely instead of producing a
    verdict. The run must complete, grade the entry, and carry the
    amount in compact scientific form that parses back to the exact
    product."""
    entries = [_gateway("rk-hash-1", "pi_1", "1")]
    provider = FakeProvider(
        "stripe",
        [_provider_record("pi_1", "1e20000000")],
        amount_scale="1e20000000",
    )
    report = run_reconciliation(entries, [provider])
    assert [v.verdict for v in report.verdicts] == [Verdict.AMOUNT_MISMATCH]
    provider_amount = report.verdicts[0].provider_amount
    assert provider_amount == "1e+40000000"
    assert Decimal(provider_amount) == Decimal("1e40000000")


def test_scaling_huge_amounts_can_still_match_exactly():
    """Compact rendering is a spelling, not an approximation: a gateway
    amount written in exponent form and a provider amount that scales
    to the same value must grade matched, with the rendered provider
    amount parsing back to the identical Decimal."""
    entries = [_gateway("rk-hash-1", "pi_1", "1e200000")]
    provider = FakeProvider(
        "stripe",
        [_provider_record("pi_1", "1e100000")],
        amount_scale="1e100000",
    )
    report = run_reconciliation(entries, [provider])
    assert [v.verdict for v in report.verdicts] == [Verdict.MATCHED]
    assert report.verdicts[0].provider_amount == "1e+200000"


def test_scaling_render_boundary_stays_fixed_point_at_the_limit():
    """The fixed-point/scientific switch is a length computed from the
    Decimal's tuple, and the boundary is exact: a scaled amount whose
    fixed-point form is exactly the 4096-character limit still renders
    fixed-point (the spelling ordinary amounts use), and one character
    past it renders scientifically. If the limit in the module changes,
    these products must be re-derived — the failures are the reminder.
    """
    at_limit = FakeProvider(
        "stripe",
        [_provider_record("pi_1", "1")],
        amount_scale="1e4095",
    )
    report = run_reconciliation([_gateway("rk-hash-1", "pi_1", "2")], [at_limit])
    assert [v.verdict for v in report.verdicts] == [Verdict.AMOUNT_MISMATCH]
    assert report.verdicts[0].provider_amount == "1" + "0" * 4095

    past_limit = FakeProvider(
        "stripe",
        [_provider_record("pi_1", "1")],
        amount_scale="1e4096",
    )
    report = run_reconciliation([_gateway("rk-hash-1", "pi_1", "2")], [past_limit])
    assert [v.verdict for v in report.verdicts] == [Verdict.AMOUNT_MISMATCH]
    assert report.verdicts[0].provider_amount == "1e+4096"

    negative_at_limit = FakeProvider(
        "stripe",
        [_provider_record("pi_1", "1")],
        amount_scale="1e-4094",
    )
    report = run_reconciliation(
        [_gateway("rk-hash-1", "pi_1", "0")], [negative_at_limit]
    )
    assert [v.verdict for v in report.verdicts] == [Verdict.AMOUNT_MISMATCH]
    assert report.verdicts[0].provider_amount == "0." + "0" * 4093 + "1"


@pytest.mark.parametrize("bad_amount", [0.1, True, False])
def test_non_string_amounts_are_rejected_at_construction(bad_amount):
    """Amounts are decimal strings by contract, and the parser must
    enforce it: Decimal accepts floats and bools, and both are silently
    wrong as money. Decimal(0.1) is the binary artifact
    0.1000000000000000055511151231257827…, so a float amount would be
    compared as that artifact rather than the amount meant; Decimal(True)
    is 1, so a bool would compare as a plausible-looking charge. Either
    must raise at construction, before any comparison — on both sides of
    the reconciliation."""
    with pytest.raises(ValueError, match="must be a decimal string"):
        _gateway("rk-hash-1", "pi_1", bad_amount)
    with pytest.raises(ValueError, match="must be a decimal string"):
        _provider_record("pi_1", bad_amount)


@pytest.mark.parametrize("bad_scale", [0.5, True])
def test_non_string_amount_scale_is_rejected(bad_scale):
    """The FakeProvider's amount_scale goes through the same parser as
    every other amount: a float or bool scale is rejected at
    construction instead of silently scaling by a binary artifact
    (or by 1, for True)."""
    with pytest.raises(ValueError, match="must be a decimal string"):
        FakeProvider("stripe", [], amount_scale=bad_scale)


class _RawRecordProvider:
    """A read-back that builds its records inside fetch_charges from a
    raw amount, the way an adapter reading provider JSON does — where an
    amount can arrive as a JSON number or a garbled spelling rather than
    the decimal string the contract requires."""

    provider = "stripe"

    def __init__(self, raw_amount):
        self._raw_amount = raw_amount

    def fetch_charges(self):
        return [
            ProviderChargeRecord(
                provider="stripe",
                provider_object_id="pi_1",
                amount=self._raw_amount,
                status=ProviderChargeStatus.CHARGED,
            )
        ]


@pytest.mark.parametrize("raw_amount", [0.1, True, "not-a-number"])
def test_unbuildable_provider_readback_grades_provider_unknown(raw_amount):
    """A read-back whose records cannot be constructed — the record
    build inside fetch_charges raises _parse_amount's ValueError — is
    not a faithful read-back. It must fail closed as provider_unknown,
    exactly like an unavailable provider: never a comparison against a
    float's binary artifact, and never an exception escaping
    run_reconciliation."""
    entries = [_gateway("rk-hash-1", "pi_1", "10.00")]
    report = run_reconciliation(entries, [_RawRecordProvider(raw_amount)])
    assert [v.verdict for v in report.verdicts] == [Verdict.PROVIDER_UNKNOWN]
    assert report.providers_unavailable == ("stripe",)


def test_one_unbuildable_readback_does_not_kill_the_run():
    """The fail-closed conversion is per provider: one provider's
    unbuildable read-back grades its own entries provider_unknown while
    another provider's entries still reconcile normally."""
    entries = [
        _gateway("rk-hash-1", "pi_1", "10.00"),
        _gateway("rk-hash-2", "ch_1", "3.00", provider="paypal"),
    ]
    good = FakeProvider("paypal", [_provider_record("ch_1", "3.00", provider="paypal")])
    report = run_reconciliation(entries, [_RawRecordProvider(0.1), good])
    by_key = {v.request_key_hash: v.verdict for v in report.verdicts}
    assert by_key == {
        "rk-hash-1": Verdict.PROVIDER_UNKNOWN,
        "rk-hash-2": Verdict.MATCHED,
    }
    assert report.providers_unavailable == ("stripe",)


@pytest.mark.parametrize(
    "charge_state",
    [ChargeState.NOT_CHARGED, ChargeState.REFUNDED, ChargeState.UNKNOWN],
)
def test_orphan_detail_when_a_skipped_entry_shares_the_key(charge_state):
    """A leftover committed provider record grades missing_at_gateway
    even when a gateway entry with the same object id exists but was
    skipped as non-charge-bearing. The verdict is right; the detail
    must be too — it may claim only that no *charge-bearing* entry
    corresponds, not that no gateway ledger entry exists."""
    entries = [_gateway("rk-hash-1", "pi_1", "10.00", charge_state=charge_state)]
    records = [_provider_record("pi_1", "10.00")]
    report = reconcile_entries(entries, records)
    assert report.non_charge_entries_skipped == 1
    orphans = report.verdicts_for(Verdict.MISSING_AT_GATEWAY)
    assert len(orphans) == 1
    assert orphans[0].detail == (
        "provider books show a committed charge with no corresponding "
        "charge-bearing gateway ledger entry"
    )


# --- Fix round 9 regressions (CodeRabbit threads on head 6a1716b2) ---


def _report_multiset(report):
    return sorted(
        (
            v.verdict.value,
            v.provider,
            v.request_key_hash,
            v.provider_object_id,
            v.gateway_amount,
            v.provider_amount,
        )
        for v in report.verdicts
    )


def _full_multiset(report):
    """Every field of every verdict, detail included, as a sorted list —
    the pin a verdict-by-verdict comparison against a literal needs."""
    return sorted(
        (
            v.verdict.value,
            v.provider,
            v.request_key_hash,
            v.provider_object_id,
            v.gateway_amount,
            v.provider_amount,
            v.detail,
        )
        for v in report.verdicts
    )


def test_unequal_remainder_allocation_is_provider_order_invariant():
    """No exact pair exists under the join key, so the remainder records
    are allocated to the gateway entry and the orphan slot. Which amount
    lands in which slot must be a fixed function of the books, not of
    read-back order: [20, 30] and [30, 20] are the same books.

    The expected multiset is derived by hand from the fixture, not from
    a run: the candidates sort committed-first, then by amount, so
    20.00 is the record the remainder classification pairs with the
    gateway entry (an amount_mismatch), and 30.00 is the leftover
    orphan (missing_at_gateway). Comparing the two orders only against
    each other would let a consistently wrong allocation pass — both
    orders could pick 30.00 together — so each order is compared
    against the literal."""
    entries = [_gateway("rk-hash-1", "pi_1", "10.00")]
    forward = [_provider_record("pi_1", "20.00"), _provider_record("pi_1", "30.00")]
    reverse = list(reversed(forward))
    expected = [
        (
            "amount_mismatch",
            "stripe",
            "rk-hash-1",
            "pi_1",
            "10.00",
            "20.00",
            "provider reports 20.00 for a charge the gateway ledger records as 10.00",
        ),
        (
            "missing_at_gateway",
            "stripe",
            None,
            "pi_1",
            None,
            "30.00",
            "provider books show a committed charge with no corresponding "
            "charge-bearing gateway ledger entry",
        ),
    ]
    assert _full_multiset(reconcile_entries(entries, forward)) == expected
    assert _full_multiset(reconcile_entries(entries, reverse)) == expected


def test_unequal_remainder_allocation_is_gateway_order_invariant():
    """Two gateway entries share one join key and neither amount matches
    a provider record. Swapping the gateway input order must not change
    which entry is paired with which provider amount.

    The expected multiset is derived by hand from the fixture:
    allocation processes gateway entries sorted by amount, so the
    10.00 entry (rk-hash-1) is classified first and takes the first
    sorted candidate (20.00); the 15.00 entry (rk-hash-2) takes the
    remaining 30.00. Both are amount_mismatches; there is no orphan.
    Each input order is compared against the literal, not against the
    other order, so a consistently swapped pairing fails."""
    entries = [
        _gateway("rk-hash-1", "pi_1", "10.00"),
        _gateway("rk-hash-2", "pi_1", "15.00"),
    ]
    records = [_provider_record("pi_1", "20.00"), _provider_record("pi_1", "30.00")]
    expected = [
        (
            "amount_mismatch",
            "stripe",
            "rk-hash-1",
            "pi_1",
            "10.00",
            "20.00",
            "provider reports 20.00 for a charge the gateway ledger records as 10.00",
        ),
        (
            "amount_mismatch",
            "stripe",
            "rk-hash-2",
            "pi_1",
            "15.00",
            "30.00",
            "provider reports 30.00 for a charge the gateway ledger records as 15.00",
        ),
    ]
    assert _full_multiset(reconcile_entries(entries, records)) == expected
    assert (
        _full_multiset(reconcile_entries(list(reversed(entries)), records)) == expected
    )


def test_readback_naming_another_provider_fails_closed():
    """A read-back fetched from 'stripe' that contains a paypal record is
    not a faithful stripe read-back, and it is certainly not a paypal
    read-back: the paypal charge must grade provider_unknown (no paypal
    read-back was supplied), never matched, and stripe is named
    unavailable."""
    entries = [_gateway("rk-hash-1", "ch_1", "3.00", provider="paypal")]
    foreign = FakeProvider(
        "stripe", [_provider_record("ch_1", "3.00", provider="paypal")]
    )
    report = run_reconciliation(entries, [foreign])
    assert [v.verdict for v in report.verdicts] == [Verdict.PROVIDER_UNKNOWN]
    assert report.providers_unavailable == ("stripe",)


def test_readback_with_one_foreign_record_poisons_the_whole_readback():
    """Even one foreign record in an otherwise well-formed read-back
    means the adapter's books cannot be trusted as that provider's:
    its own provider's entries also fail closed."""
    entries = [_gateway("rk-hash-1", "pi_1", "10.00")]
    mixed = FakeProvider(
        "stripe",
        [
            _provider_record("pi_1", "10.00"),
            _provider_record("ch_9", "1.00", provider="paypal"),
        ],
    )
    report = run_reconciliation(entries, [mixed])
    assert [v.verdict for v in report.verdicts] == [Verdict.PROVIDER_UNKNOWN]
    assert report.providers_unavailable == ("stripe",)


# --- Fix round 10 regressions (CodeRabbit threads on head a3ced62) ---
#
# Finding 1: the fresh Context built by _exact_product copies every
# attribute it is not given — traps and flags alike — from
# decimal.DefaultContext. Round 5 closed the ambient-getcontext() copy
# (localcontext), but DefaultContext is a second, process-global copy
# source: any code that enables the Inexact trap there, or leaves the
# Inexact flag set there, reaches into every later _exact_product call.
# A below-Emin product signals Inexact, so with the trap inherited the
# multiply raised decimal.Inexact — neither InvalidOperation nor a
# ValueError, so it escaped run_reconciliation's handler and killed the
# run; with the flag inherited, every scaled amount was condemned as
# inexact however exact it was. Each test below restores the global
# state it pollutes.


def test_scaling_survives_inexact_trap_enabled_on_default_context():
    """DefaultContext.traps[Inexact] = True must not reach the scaling
    multiplication. Ordinary exact scaling grades exactly as unpolluted,
    and the below-Emin product — the case that actually signals Inexact
    — fails closed as provider_unknown instead of raising Inexact out
    of the run. On the pre-fix code the second report never exists: the
    multiply raises."""
    import decimal

    saved_trap = decimal.DefaultContext.traps[Inexact]
    try:
        decimal.DefaultContext.traps[Inexact] = True
        entries = [_gateway("rk-hash-1", "pi_1", "10.00")]
        provider = FakeProvider(
            "stripe",
            [_provider_record("pi_1", "10.00")],
            amount_scale="0.5",
        )
        report = run_reconciliation(entries, [provider])
        assert [v.verdict for v in report.verdicts] == [Verdict.AMOUNT_MISMATCH]
        assert report.verdicts[0].provider_amount == "5.000"

        from decimal import MIN_EMIN

        entries = [_gateway("rk-hash-1", "pi_1", "0")]
        provider = FakeProvider(
            "stripe",
            [_provider_record("pi_1", f"1e{MIN_EMIN}")],
            amount_scale=f"1e{MIN_EMIN}",
        )
        report = run_reconciliation(entries, [provider])
        assert [v.verdict for v in report.verdicts] == [Verdict.PROVIDER_UNKNOWN]
        assert report.providers_unavailable == ("stripe",)
    finally:
        decimal.DefaultContext.traps[Inexact] = saved_trap


def test_scaling_survives_default_context_flags_and_ambient_pollution():
    """A fresh Context also copies its starting flags from
    DefaultContext: a stale Inexact flag there condemned every scaled
    amount as inexact on the pre-fix code, before any multiplication
    happened. Combined with the round-5 ambient pollution (Inexact flag
    set and trap enabled on the ambient context), the scaled verdicts
    must still be exactly the unpolluted ones."""
    import decimal

    saved_flag = decimal.DefaultContext.flags[Inexact]
    ambient = getcontext()
    saved_ambient_trap = ambient.traps[Inexact]
    try:
        decimal.DefaultContext.flags[Inexact] = True
        Decimal(1) / Decimal(3)  # inexact under the ambient context
        assert ambient.flags[Inexact] is True
        ambient.traps[Inexact] = True
        entries = [
            _gateway("rk-hash-1", "pi_1", "10.00"),
            _gateway("rk-hash-2", "pi_2", "4.00"),
            _gateway("rk-hash-3", "pi_3", "1.00"),
        ]
        provider = FakeProvider(
            "stripe",
            [
                _provider_record("pi_1", "10.00"),
                _provider_record("pi_2", "4.00"),
                _provider_record("pi_3", "1.00"),
            ],
            amount_scale="0.5",
        )
        report = run_reconciliation(entries, [provider])
        assert [v.verdict for v in report.verdicts] == [Verdict.AMOUNT_MISMATCH] * 3
        assert report.verdicts[0].provider_amount == "5.000"
    finally:
        decimal.DefaultContext.flags[Inexact] = saved_flag
        ambient.traps[Inexact] = saved_ambient_trap
        ambient.clear_flags()


def test_scaling_overflow_with_default_context_traps_rewired_fails_closed():
    """The overflow route must not depend on which traps the process
    happens to inherit. With DefaultContext's Overflow trap disabled
    and its Inexact trap enabled, the pre-fix multiply signalled
    Overflow untrapped (yielding Infinity) and Inexact trapped —
    raising Inexact out of the run. The product beyond Emax is not a
    usable read-back in any trap configuration: it grades
    provider_unknown, never amount_mismatch, and never raises."""
    import decimal
    from decimal import MAX_EMAX, Overflow

    saved_overflow_trap = decimal.DefaultContext.traps[Overflow]
    saved_inexact_trap = decimal.DefaultContext.traps[Inexact]
    try:
        decimal.DefaultContext.traps[Overflow] = False
        decimal.DefaultContext.traps[Inexact] = True
        entries = [_gateway("rk-hash-1", "pi_1", "1")]
        provider = FakeProvider(
            "stripe",
            [_provider_record("pi_1", f"1e{MAX_EMAX}")],
            amount_scale=f"1e{MAX_EMAX}",
        )
        report = run_reconciliation(entries, [provider])
        assert [v.verdict for v in report.verdicts] == [Verdict.PROVIDER_UNKNOWN]
        assert report.providers_unavailable == ("stripe",)
    finally:
        decimal.DefaultContext.traps[Overflow] = saved_overflow_trap
        decimal.DefaultContext.traps[Inexact] = saved_inexact_trap


# --- Fix round 11 regressions (Cursor Bugbot threads on head afbed055) ---
#
# Finding 1: ProviderChargeRecord accepted a raw string status at
# construction (dataclasses do not enforce field types), and
# reconciliation then dereferenced it — the candidate sort reads the
# status value — raising AttributeError mid-run, which
# run_reconciliation does not convert. The status is now validated in
# __post_init__, so construction raises ValueError and the round-7
# fail-closed route covers it: an adapter that builds such a record
# inside fetch_charges grades its provider provider_unknown.


@pytest.mark.parametrize("raw_status", ["charged", "failed"])
def test_raw_string_status_is_rejected_at_construction(raw_status):
    """A raw string status must raise ValueError at construction, on
    either side of the committed split: "charged" would otherwise crash
    the candidate sort, and "failed" would crash the remainder detail
    that names the status — both mid-run, after verdicts have started.
    On the pre-fix code construction succeeds silently and this test
    fails with DID NOT RAISE."""
    with pytest.raises(ValueError, match="status must be a ProviderChargeStatus"):
        ProviderChargeRecord(
            provider="stripe",
            provider_object_id="pi_1",
            amount="10.00",
            status=raw_status,
        )


class _RawStatusProvider:
    """A read-back that builds its records inside fetch_charges with a
    raw string status, the way an adapter forwarding a status field
    straight out of provider JSON would."""

    provider = "stripe"

    def fetch_charges(self):
        return [
            ProviderChargeRecord(
                provider="stripe",
                provider_object_id="pi_1",
                amount="10.00",
                status="charged",
            )
        ]


def test_unbuildable_status_readback_grades_provider_unknown():
    """A read-back whose records carry a raw string status cannot be
    constructed faithfully, so it fails closed exactly like an
    unbuildable amount (round 7): the provider is named unavailable and
    its entries grade provider_unknown. On the pre-fix code the record
    constructs fine inside fetch_charges and the AttributeError from
    the candidate sort escapes run_reconciliation instead."""
    entries = [_gateway("rk-hash-1", "pi_1", "10.00")]
    report = run_reconciliation(entries, [_RawStatusProvider()])
    assert [v.verdict for v in report.verdicts] == [Verdict.PROVIDER_UNKNOWN]
    assert report.providers_unavailable == ("stripe",)


def test_valid_statuses_are_unaffected_by_construction_validation():
    """Guard, not a regression: every ProviderChargeStatus member still
    constructs, the committed split is unchanged (CHARGED is the only
    committed status), and an ordinary honest book still matches. This
    passes on the pre-fix code too — it pins what the new validation
    must not break."""
    for status in ProviderChargeStatus:
        record = _provider_record("pi_1", "10.00", status=status)
        assert record.is_committed_charge is (status is ProviderChargeStatus.CHARGED)
    entries = [_gateway("rk-hash-1", "pi_1", "10.00")]
    report = reconcile_entries(entries, [_provider_record("pi_1", "10.00")])
    assert [v.verdict for v in report.verdicts] == [Verdict.MATCHED]


# --- Fix round 12 regressions (CodeRabbit thread on head 6558118) ---
#
# ProviderChargeRecord validated its amount and its status at
# construction but not provider_object_id: a None (or otherwise
# non-string) id was accepted silently, and a read-back mixing a None
# id with a string id under one provider then raised TypeError in the
# orphan sort inside reconcile_entries — escaping run_reconciliation,
# so no provider got a report at all. The id is now validated in
# __post_init__ like the other fields, so construction raises
# ValueError and an adapter building such a record inside
# fetch_charges fails closed to provider_unknown (rounds 7 and 11
# route). Blank strings are deliberately NOT rejected: they cannot
# crash anything (a blank-id provider record grades
# missing_at_gateway as an orphan today, data rather than an
# exception), and gateway-side blank entry ids are already unjoinable
# by the _join_key guard — rejecting them here would change verdict
# semantics, not close a crash.


@pytest.mark.parametrize("bad_object_id", [None, 123])
def test_non_string_provider_object_id_is_rejected_at_construction(bad_object_id):
    """A None or non-string provider_object_id must raise ValueError
    at construction: it is the join key, and reconciliation sorts and
    compares it as a string. On the pre-fix code construction succeeds
    silently and this test fails with DID NOT RAISE."""
    with pytest.raises(ValueError, match="provider_object_id must be a str"):
        ProviderChargeRecord(
            provider="stripe",
            provider_object_id=bad_object_id,
            amount="10.00",
            status=ProviderChargeStatus.CHARGED,
        )


class _NoneIdProvider:
    """A read-back that builds its records inside fetch_charges, one
    with a None provider_object_id — the shape an adapter produces
    when the provider's JSON omits the id field for a charge."""

    provider = "stripe"

    def fetch_charges(self):
        return [
            ProviderChargeRecord(
                provider="stripe",
                provider_object_id=None,
                amount="10.00",
                status=ProviderChargeStatus.CHARGED,
            ),
            ProviderChargeRecord(
                provider="stripe",
                provider_object_id="pi_1",
                amount="10.00",
                status=ProviderChargeStatus.CHARGED,
            ),
        ]


def test_none_object_id_readback_grades_provider_unknown():
    """A read-back containing a None-id record cannot be constructed
    faithfully, so it fails closed like an unbuildable amount or
    status: the provider is named unavailable and its entries grade
    provider_unknown — and the run still completes, so a healthy
    second provider reconciles normally. On the pre-fix code the
    TypeError from the orphan sort escapes run_reconciliation and
    this test fails with that escape."""
    entries = [
        _gateway("rk-hash-1", "pi_1", "10.00"),
        _gateway("rk-hash-2", "adyen_1", "2.50", provider="adyen"),
    ]
    healthy = FakeProvider(
        "adyen", [_provider_record("adyen_1", "2.50", provider="adyen")]
    )
    report = run_reconciliation(entries, [_NoneIdProvider(), healthy])
    assert [v.verdict for v in report.verdicts] == [
        Verdict.PROVIDER_UNKNOWN,
        Verdict.MATCHED,
    ]
    assert report.providers_unavailable == ("stripe",)


def test_string_object_ids_with_spaces_are_unaffected():
    """Guard, not a regression: ordinary string ids — including ids
    with spaces inside or around the meaningful characters, which are
    just spellings the join must match exactly — still construct and
    reconcile. This passes on the pre-fix code too; it pins that the
    new validation rejects only non-strings, never unusual strings."""
    entries = [_gateway("rk-hash-1", "pi_1 ", "10.00")]
    records = [_provider_record("pi_1 ", "10.00")]
    report = reconcile_entries(entries, records)
    assert [v.verdict for v in report.verdicts] == [Verdict.MATCHED]


# --- Fix round 13 regressions (construction-boundary completion) ---
#
# Round 12 closed ProviderChargeRecord.provider_object_id, but an
# independent sibling-field sweep of that head found the construction
# boundary still incomplete: four more fields accepted wrong-typed
# values at construction and crashed reconcile_entries instead.
# ProviderChargeRecord.provider non-string (None, a number, bytes)
# cannot be ordered against the string provider names in the orphan
# sort, and an unhashable provider raises at the grouping insert —
# both TypeErrors escape run_reconciliation via the adapter route.
# GatewayLedgerEntry.provider_object_id non-string (an int, a bool)
# raises AttributeError in the join key's blank check, and
# GatewayLedgerEntry.request_key_hash None / tool non-string raise
# TypeError in the allocation sort when the preceding fields tie;
# gateway entries never pass the fetch_charges catch, so those
# exceptions escape run_reconciliation outright. All four fields are
# now validated in __post_init__, like the fields before them.
# request_key_hash is validated str-only: unlike the gateway object
# id it is a required field with no absent case — no code in the tree
# constructs an entry without one, and the only None request_key_hash
# in the module is on EntryVerdict, where it is documented.
# charge_state is deliberately still not validated (round 11:
# decision-log ChargeState members are legitimate by-value inputs),
# and neither is the gateway entry's provider name, for which the
# sweep found no crash.


@pytest.mark.parametrize("bad_provider", [None, 123, b"stripe"])
def test_non_string_provider_name_is_rejected_at_construction(bad_provider):
    """A None, numeric or bytes provider name must raise ValueError
    at construction: the name is half the join key and a sort key in
    the orphan pass, which orders records by (provider,
    provider_object_id) across every provider in the run. On the
    pre-fix code construction succeeds silently and this test fails
    with DID NOT RAISE."""
    with pytest.raises(ValueError, match="provider must be a str"):
        ProviderChargeRecord(
            provider=bad_provider,
            provider_object_id="pi_1",
            amount="10.00",
            status=ProviderChargeStatus.CHARGED,
        )


class _NoneNameProvider:
    """A read-back that names itself None and builds its records with
    a None provider inside fetch_charges — the shape an adapter
    produces when the provider name comes out of the same payload as
    the records and the field is missing. Naming itself None matters:
    a read-back whose records name a different provider than itself is
    already caught by the foreign-provider check, so its records only
    reach reconciliation when the names agree."""

    provider = None

    def fetch_charges(self):
        return [
            ProviderChargeRecord(
                provider=None,
                provider_object_id="pi_1",
                amount="10.00",
                status=ProviderChargeStatus.CHARGED,
            )
        ]


def test_none_provider_name_readback_fails_closed():
    """A read-back whose records carry a None provider name cannot be
    constructed faithfully, so it fails closed like an unbuildable
    amount, status or object id: the provider is named unavailable and
    a healthy second provider still reconciles normally. On the
    pre-fix code the records construct fine inside fetch_charges and
    the TypeError from the orphan sort ('<' not supported between
    instances of 'str' and 'NoneType') escapes run_reconciliation."""
    entries = [_gateway("rk-hash-1", "pi_1", "10.00")]
    healthy = FakeProvider("stripe", [_provider_record("pi_1", "10.00")])
    report = run_reconciliation(entries, [_NoneNameProvider(), healthy])
    assert [v.verdict for v in report.verdicts] == [Verdict.MATCHED]
    assert report.providers_unavailable == (None,)


@pytest.mark.parametrize("bad_object_id", [123, True])
def test_non_string_gateway_object_id_is_rejected_at_construction(bad_object_id):
    """An int or bool gateway provider_object_id must raise ValueError
    at construction: the join key calls .strip() on it for the blank
    check. None remains legitimate — an entry that lacks an id
    reconciles to provider_unknown. On the pre-fix code construction
    succeeds silently and this test fails with DID NOT RAISE."""
    with pytest.raises(ValueError, match="provider_object_id must be a str or None"):
        _gateway("rk-hash-1", bad_object_id, "10.00")


def test_int_gateway_object_id_fails_at_construction_not_inside_the_run():
    """The pre-fix crash shape: an entry carrying an int object id,
    reconciled against a healthy provider. Gateway entries never pass
    the fetch_charges catch, so the AttributeError from the join key's
    blank check ('int' object has no attribute 'strip') escaped
    run_reconciliation and no provider got a report. The entry now
    raises ValueError where it is built, before any run is attempted —
    on the pre-fix code this test fails with the AttributeError escape
    itself."""
    healthy = FakeProvider("stripe", [_provider_record("pi_1", "10.00")])
    with pytest.raises(ValueError, match="provider_object_id must be a str or None"):
        run_reconciliation([_gateway("rk-hash-1", 123, "10.00")], [healthy])


@pytest.mark.parametrize("bad_hash", [None, 123])
def test_non_string_request_key_hash_is_rejected_at_construction(bad_hash):
    """A None or non-string request_key_hash must raise ValueError at
    construction: the hash is a field of the allocation sort tuple,
    and unlike the gateway object id it has no legitimate absent case.
    On the pre-fix code construction succeeds silently and this test
    fails with DID NOT RAISE."""
    with pytest.raises(ValueError, match="request_key_hash must be a str"):
        GatewayLedgerEntry(
            request_key_hash=bad_hash,
            tool="payments.charge",
            provider="stripe",
            amount="10.00",
            charge_state=ChargeState.CHARGED,
            provider_object_id="pi_1",
        )


def test_none_request_key_hash_fails_at_construction_not_in_the_sort():
    """The pre-fix crash shape: two charge-bearing entries under one
    join key with equal amount value and spelling, one hash None and
    one a string — the allocation sort reached the hash and raised
    TypeError ('<' not supported between instances of 'str' and
    'NoneType'), escaping run_reconciliation's caller. The None-hash
    entry now raises ValueError at construction — on the pre-fix code
    this test fails with the TypeError escape itself."""
    with pytest.raises(ValueError, match="request_key_hash must be a str"):
        reconcile_entries(
            [_gateway(None, "pi_1", "10.00"), _gateway("rk-hash-2", "pi_1", "10.00")],
            [_provider_record("pi_1", "10.00")],
        )


@pytest.mark.parametrize("bad_tool", [None, 123])
def test_non_string_tool_is_rejected_at_construction(bad_tool):
    """A None or non-string tool must raise ValueError at
    construction: the tool is the last field of the allocation sort
    tuple before the input index, so it is compared whenever two
    entries tie on join key, amount and request-key hash. On the
    pre-fix code construction succeeds silently and this test fails
    with DID NOT RAISE."""
    with pytest.raises(ValueError, match="tool must be a str"):
        GatewayLedgerEntry(
            request_key_hash="rk-hash-1",
            tool=bad_tool,
            provider="stripe",
            amount="10.00",
            charge_state=ChargeState.CHARGED,
            provider_object_id="pi_1",
        )


def test_none_tool_fails_at_construction_not_in_the_sort():
    """The pre-fix crash shape: two entries identical in join key,
    amount value and spelling, and request-key hash, one tool None —
    the allocation sort reached the tool and raised TypeError. The
    None-tool entry now raises ValueError at construction — on the
    pre-fix code this test fails with the TypeError escape itself."""

    def entry(tool):
        return GatewayLedgerEntry(
            request_key_hash="rk-hash-1",
            tool=tool,
            provider="stripe",
            amount="10.00",
            charge_state=ChargeState.CHARGED,
            provider_object_id="pi_1",
        )

    with pytest.raises(ValueError, match="tool must be a str"):
        reconcile_entries(
            [entry(None), entry("payments.refund")], [_provider_record("pi_1", "10.00")]
        )


def test_valid_constructions_are_unaffected_by_boundary_completion():
    """Guard, not a regression: the constructions that were always
    legitimate still work and grade exactly as before — a gateway
    entry with no object id grades provider_unknown, an ordinary entry
    and record match, and string spellings are untouched throughout.
    This passes on the pre-fix code too; it pins what the new
    validations must not reject."""
    entries = [
        _gateway("rk-hash-1", None, "10.00"),
        _gateway("rk-hash-2", "pi_2", "2.50"),
    ]
    records = [_provider_record("pi_2", "2.50")]
    report = reconcile_entries(entries, records)
    assert [v.verdict for v in report.verdicts] == [
        Verdict.PROVIDER_UNKNOWN,
        Verdict.MATCHED,
    ]


# --- Fix round 14 regressions (Cursor Bugbot thread on head 9b3f840) ---
#
# Rounds 12–13 validated every ProviderChargeRecord and
# GatewayLedgerEntry field at construction, but the unavailable-
# provider names recorded in the report never pass a constructor:
# run_reconciliation appends each failed adapter's raw .provider
# attribute verbatim, and reconcile_entries assembles the report with
# tuple(sorted(unavailable)). One malformed name alone cannot crash
# that sort, but two names of unorderable types can — None (an adapter
# whose name came out of a payload that omitted it) beside the string
# "adyen" raises TypeError at the sort, the exception escapes
# run_reconciliation, and every provider in the run loses its report.
# The direct reconcile_entries route with a caller-supplied
# unavailable_providers=[None, "adyen"] crashes identically. The sort
# now uses a key that orders string names first, in plain string
# order, and non-string names after them by their string form, so the
# ordering is total; the tuple still carries the raw recorded names,
# and all-string ordering is exactly what it was.


def test_mixed_none_and_string_unavailable_names_complete():
    """reconcile_entries with unavailable names None and "adyen"
    completes and records both names, strings first. On the pre-fix
    code the report assembly's sorted() raises TypeError ('<' not
    supported between instances of 'str' and 'NoneType') and no
    report is produced at all."""
    report = reconcile_entries([], [], unavailable_providers=[None, "adyen"])
    assert report.verdicts == ()
    assert report.providers_unavailable == ("adyen", None)


def test_mixed_int_and_string_unavailable_names_complete_in_any_order():
    """An int name beside a string name completes the same way, and
    the recorded order does not depend on the order the names were
    supplied in. On the pre-fix code both calls raise the sort
    TypeError."""
    for names in ([123, "adyen"], ["adyen", 123]):
        report = reconcile_entries([], [], unavailable_providers=names)
        assert report.providers_unavailable == ("adyen", 123)


def test_failing_adapters_with_malformed_names_still_report():
    """Two failing adapters, one naming itself None, fail closed as
    data: both names are recorded unavailable and the run completes,
    so the stripe entry grades provider_unknown instead of the whole
    run dying. FakeProvider does not validate the name it is given,
    which is the malformed shape — an adapter object whose .provider
    came out of a payload that omitted it. On the pre-fix code the
    TypeError from the unavailable sort escapes run_reconciliation."""
    entries = [_gateway("rk-hash-1", "pi_1", "10.00")]
    failing = [
        FakeProvider(None, available=False),
        FakeProvider("adyen", available=False),
    ]
    report = run_reconciliation(entries, failing)
    assert [v.verdict for v in report.verdicts] == [Verdict.PROVIDER_UNKNOWN]
    assert report.providers_unavailable == ("adyen", None)


def test_malformed_failing_adapters_beside_a_healthy_adapter_keep_its_report():
    """The None-named failing adapter beside a healthy stripe adapter
    still returns the healthy provider's report: the entry matches and
    both failed names are recorded. (The second failing adapter is
    what trips the pre-fix sort — a lone malformed name never could.)
    On the pre-fix code the TypeError escapes run_reconciliation and
    the healthy provider gets no report."""
    entries = [_gateway("rk-hash-1", "pi_1", "10.00")]
    healthy = FakeProvider("stripe", [_provider_record("pi_1", "10.00")])
    failing = [
        FakeProvider(None, available=False),
        FakeProvider("adyen", available=False),
    ]
    report = run_reconciliation(entries, [*failing, healthy])
    assert [v.verdict for v in report.verdicts] == [Verdict.MATCHED]
    assert report.providers_unavailable == ("adyen", None)


def test_unavailable_name_ordering_guards():
    """Guards, not regressions: these pass on the pre-fix code too and
    pin what the new sort key must not change. All-string names keep
    exactly their plain string order, and a lone malformed name is
    recorded raw, as the sole element."""
    report = reconcile_entries(
        [], [], unavailable_providers=["stripe", "adyen", "paypal"]
    )
    assert report.providers_unavailable == ("adyen", "paypal", "stripe")
    entries = [_gateway("rk-hash-1", "pi_1", "10.00")]
    healthy = FakeProvider("stripe", [_provider_record("pi_1", "10.00")])
    report = run_reconciliation(entries, [FakeProvider(None, available=False), healthy])
    assert [v.verdict for v in report.verdicts] == [Verdict.MATCHED]
    assert report.providers_unavailable == (None,)
