"""Tier-1 provider-truth reconciliation: Phase 0.3 of the evidence roadmap.

The gateway's own ledger is one system of record; a provider's books are a
second, independent one. Tier 1 compares the two, per charged entry, and
reports where they disagree. It exists because every client-side budget or
debit ledger ultimately trusts provider-reported usage (the Token Budgets
catalog's charge-truthfulness assumption, A7): a provider that under-reports
by a factor of two makes a correct gateway ledger look wrong, or, read the
other way, lets overspend pass undetected, unless something reconciles the
gateway's record against the provider's after the fact.

Design rules, mirroring the rest of the evidence package:

- **Per-entry verdicts, never a global pass.** Each gateway charge and each
  unmatched provider charge gets its own verdict. The roll-up is counts,
  not a boolean: a report in which 99 entries match and 1 does not is a
  report about that 1 entry, not a green checkmark.
- **Fail closed on the unknown.** A provider whose read-back is missing or
  unavailable yields ``provider_unknown`` verdicts. An exception from a
  provider is never swallowed into ``matched``.
- **Amounts are strings, compared as ``Decimal``.** Money travels as
  strings throughout this codebase (see ``app.services.signing_keys``);
  comparison parses both sides to ``Decimal`` so ``"1.0"`` and ``"1.00"``
  are the same amount and no float ever touches a charge.

This module is additive: it is not wired into the gateway invoke hot path,
and it performs **no live provider calls**. Read-back arrives through the
:class:`ProviderReadback` interface; the only implementation shipped here
is the deterministic :class:`FakeProvider` used by tests and offline runs.
Reading real provider books is a separate, gated staging activity.

What Tier 1 does *not* establish: anything about tool effects that have no
provider ledger. A charge that exists in a provider's books is evidence the
charge happened; the absence of a ledger entry for a non-charge effect is
not evidence about that effect at all.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import (
    MAX_EMAX,
    MIN_EMIN,
    ROUND_HALF_EVEN,
    Clamped,
    Context,
    Decimal,
    DivisionByZero,
    FloatOperation,
    Inexact,
    InvalidOperation,
    Overflow,
    Rounded,
    Subnormal,
    Underflow,
)
from enum import Enum
from typing import Iterable, Protocol, runtime_checkable


class ChargeState(str, Enum):
    """Charge state of a gateway ledger entry.

    Values mirror ``app.evidence.decision_log.ChargeState`` (Phase 0) so a
    decision-log record and a ledger entry interconvert by value; the enum
    is redeclared here so this module stands alone on main before the
    decision log lands.
    """

    NOT_CHARGED = "not_charged"
    CHARGED = "charged"
    REFUNDED = "refunded"
    CHARGE_RETAINED = "charge_retained"
    UNKNOWN = "unknown"


#: Charge states that assert money moved and therefore must reconcile
#: against the provider's books.
CHARGE_BEARING_STATES = frozenset({ChargeState.CHARGED, ChargeState.CHARGE_RETAINED})


class ProviderChargeStatus(str, Enum):
    """Status of a charge as the *provider* reports it."""

    CHARGED = "charged"
    REFUNDED = "refunded"
    FAILED = "failed"
    PENDING = "pending"


class Verdict(str, Enum):
    """Per-entry reconciliation verdict. There is deliberately no aggregate
    verdict: see the module docstring."""

    MATCHED = "matched"
    AMOUNT_MISMATCH = "amount_mismatch"
    MISSING_AT_PROVIDER = "missing_at_provider"
    MISSING_AT_GATEWAY = "missing_at_gateway"
    PROVIDER_UNKNOWN = "provider_unknown"


def _parse_amount(raw: str, *, field: str) -> Decimal:
    """Parse an amount, which the module contract requires to be a
    decimal *string*.

    The type check is not pedantry: ``Decimal`` happily accepts floats
    and bools, and both are silently wrong as money. A float is stored
    as its binary expansion (``Decimal(0.1)`` is
    0.1000000000000000055511151231257827…), so a charge read back as a
    JSON number would be compared as that artifact instead of the
    amount the provider meant; a bool is an int in disguise
    (``Decimal(True)`` is 1). Either must be rejected here, before any
    comparison, not discovered as a phantom mismatch downstream. Every
    caller passes a field declared ``str`` (the two record types'
    ``amount`` and ``FakeProvider``'s ``amount_scale``); nothing in the
    module passes an already-parsed ``Decimal`` in, so non-strings are
    rejected outright rather than accommodated.
    """
    if not isinstance(raw, str):
        raise ValueError(f"{field} must be a decimal string, got {raw!r}")
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise ValueError(f"{field} must be a decimal string, got {raw!r}") from None
    if not value.is_finite():
        raise ValueError(f"{field} must be a finite decimal string, got {raw!r}")
    return value


def _exact_product(left: Decimal, right: Decimal) -> Decimal:
    """Multiply two amounts exactly, whatever their precision or exponent.

    The default Decimal context endangers an amount twice over. Its 28
    significant digits round a longer product, and a rounded amount can
    grade ``matched`` against a gateway amount it actually differs from.
    Its exponent range (±999999) is worse: a product below Emin underflows
    to exactly zero (a provider amount of 1e-999999 scaled by 1e-999999
    graded ``matched`` against a gateway "0"), and a product above Emax
    raises ``decimal.Overflow`` out of the read-back entirely. So the
    multiplication context sizes its precision to the operands, an exact
    product needs at most as many significant digits as both operands
    have between them, and widens its exponent range to the decimal
    module's own limits.

    The context is built fresh, never inherited from the ambient one.
    Decimal flags are sticky and process-global: any earlier inexact
    Decimal operation in this process, a test, a request handler, any
    code running under the ambient context, leaves its ``Inexact``
    flag set, and a ``localcontext()`` copy inherits that flag, after
    which the exactness check below would condemn every scaled amount,
    however exact. (This is not hypothetical: in the full test suite an
    unrelated action-invocation test does ambient inexact Decimal math
    before this module's tests run, and every scaled verdict came back
    ``provider_unknown``.) Ambient traps leak through a copy the same
    way.

    A fresh context alone does not finish the job, because a context
    copies every attribute it is not given, traps and starting flags
    alike, from the decimal module's DefaultContext, which is just as
    process-global: any code that enables a trap there, or leaves a
    flag set there, reaches into this multiplication. A below-Emin
    product signals Inexact, so an inherited Inexact trap made the
    multiply raise decimal.Inexact, which is neither of the exceptions
    the old code caught, nor a ValueError, so it escaped
    ``run_reconciliation``'s handler and killed the whole run; an
    inherited Inexact flag condemned every product before the multiply
    even ran. So every attribute that can reach the multiplication is
    set here: precision, exponent range, and rounding explicitly, the
    trap for every signal a multiply can raise explicitly off, and the
    flags cleared after construction. Failure is then read off the
    result, never raised by it: a product beyond Emax comes back as
    Infinity rather than raising Overflow, and the checks below route
    it exactly where the trapped version went.

    A product that still cannot be represented exactly (operands already
    at those limits) is not a usable read-back: this raises
    :class:`ProviderUnavailableError`, so the provider's entries grade
    ``provider_unknown``, the module's fail-closed verdict for books
    that cannot be obtained faithfully, instead of escaping as an
    exception or, worse, rounding into a match.
    """
    precision = len(left.as_tuple().digits) + len(right.as_tuple().digits)
    context = Context(
        prec=precision,
        Emax=MAX_EMAX,
        Emin=MIN_EMIN,
        rounding=ROUND_HALF_EVEN,
        traps={
            InvalidOperation: False,
            DivisionByZero: False,
            Overflow: False,
            Underflow: False,
            Subnormal: False,
            Inexact: False,
            Rounded: False,
            Clamped: False,
            FloatOperation: False,
        },
    )
    context.clear_flags()
    product = context.multiply(left, right)
    if not product.is_finite():
        raise ProviderUnavailableError(
            "scaled provider amount is outside the representable "
            "range; the read-back cannot be trusted as exact"
        )
    if context.flags[Inexact] or (product == 0 and left != 0 and right != 0):
        raise ProviderUnavailableError(
            "scaled provider amount cannot be represented exactly; "
            "the read-back cannot be trusted as exact"
        )
    return product


@dataclass(frozen=True)
class GatewayLedgerEntry:
    """One charge-bearing line from the gateway's ledger.

    ``request_key_hash`` is a hash of the caller's request (idempotency)
    key; the raw key is never stored. ``provider_object_id`` is the
    provider's own identifier for the charge (e.g. a payment intent id)
    when the gateway knows it; matching is impossible without it, and an
    entry that lacks one reconciles to ``provider_unknown``, not to a
    guess. ``amount`` is a decimal string.

    The fields reconciliation consumes as strings are type-checked at
    construction, for the same reason the amount is parsed there:
    dataclasses do not enforce field types, and the join key and the
    allocation sort consume ``provider_object_id``, ``request_key_hash``
    and ``tool`` as strings, a non-string survives construction and
    then crashes the run mid-reconciliation (an AttributeError from the
    join key's blank check, a TypeError from the allocation sort), and
    gateway entries never pass the ``fetch_charges`` catch that
    converts provider-side construction failures into verdicts, so the
    exception escapes :func:`run_reconciliation` outright. Raising
    ``ValueError`` here fails fast at the gateway's own construction
    site instead: a wrong-typed ledger field is a bug in the code
    building the entry, and it surfaces there rather than as a crashed
    reconciliation. ``provider_object_id`` may be ``None``, an entry
    that lacks one is legitimate and reconciles to
    ``provider_unknown``, but ``request_key_hash`` may not: it is a
    required field with no absent case, and every entry carries the
    hash of the request that produced it.
    """

    request_key_hash: str
    tool: str
    provider: str
    amount: str
    charge_state: ChargeState
    provider_object_id: str | None = None

    def __post_init__(self) -> None:
        _parse_amount(self.amount, field="amount")
        if not isinstance(self.request_key_hash, str):
            raise ValueError(
                f"request_key_hash must be a str, got {self.request_key_hash!r}"
            )
        if not isinstance(self.tool, str):
            raise ValueError(f"tool must be a str, got {self.tool!r}")
        if self.provider_object_id is not None and not isinstance(
            self.provider_object_id, str
        ):
            raise ValueError(
                "provider_object_id must be a str or None, "
                f"got {self.provider_object_id!r}"
            )

    @property
    def amount_decimal(self) -> Decimal:
        return Decimal(self.amount)

    @property
    def is_charge_bearing(self) -> bool:
        return self.charge_state in CHARGE_BEARING_STATES


@dataclass(frozen=True)
class ProviderChargeRecord:
    """One charge as read back from a provider's books.

    ``amount`` is a decimal string, exactly as reported; reconciliation,
    not the provider adapter, owns the comparison, so an adapter must not
    "helpfully" normalise amounts before handing records over.

    ``status`` is type-checked at construction, for the same reason the
    amount is parsed there: dataclasses do not enforce field types, and
    reconciliation consumes the status by identity (the committed-charge
    check) and by attribute (its value, in the candidate sort order). A
    raw string status, exactly what an adapter reading provider JSON
    might pass, would survive construction and then crash the run
    mid-reconciliation with an AttributeError that
    :func:`run_reconciliation` does not convert. Raising ``ValueError``
    here instead routes it through the same fail-closed path as an
    unbuildable amount: an adapter that constructs such a record inside
    ``fetch_charges`` grades its provider ``provider_unknown``.

    ``provider_object_id`` is type-checked at construction for the same
    reason: it is the join key, and reconciliation compares and sorts
    it as a string. A ``None`` id, what an adapter gets when the
    provider's JSON omits the field, would survive construction and
    then raise a TypeError in the orphan sort when it met a string id
    under the same provider, escaping :func:`run_reconciliation` and
    leaving every provider in the run without a report. Raising
    ``ValueError`` here routes it through the same fail-closed path as
    an unbuildable amount or status. Blank strings are not rejected:
    they sort and compare like any other string, and a blank-id record
    grades ``missing_at_gateway`` as an orphan rather than crashing,
    only a non-string is unrepresentable as a join key.

    ``provider`` is type-checked at construction for the same reason:
    it is half of the join key, and the orphan pass orders the
    surviving records by ``(provider, provider_object_id)``, so a
    non-string provider, ``None`` when the provider's JSON omits the
    name, a number, bytes, cannot be ordered against the string names
    of the other providers in the run and raises TypeError there,
    while an unhashable one raises it at the grouping insert. Either
    way the exception escapes :func:`run_reconciliation` and every
    provider in the run loses its report. Raising ``ValueError`` here
    routes it through the same fail-closed path as an unbuildable
    amount, status or object id.
    """

    provider: str
    provider_object_id: str
    amount: str
    status: ProviderChargeStatus

    def __post_init__(self) -> None:
        _parse_amount(self.amount, field="amount")
        if not isinstance(self.status, ProviderChargeStatus):
            raise ValueError(
                f"status must be a ProviderChargeStatus, got {self.status!r}"
            )
        if not isinstance(self.provider_object_id, str):
            raise ValueError(
                f"provider_object_id must be a str, got {self.provider_object_id!r}"
            )
        if not isinstance(self.provider, str):
            raise ValueError(f"provider must be a str, got {self.provider!r}")

    @property
    def amount_decimal(self) -> Decimal:
        return Decimal(self.amount)

    @property
    def is_committed_charge(self) -> bool:
        return self.status is ProviderChargeStatus.CHARGED


class ProviderUnavailableError(Exception):
    """A provider read-back could not be obtained at all.

    Adapters raise this (and only this) for unavailability; reconciliation
    converts it into ``provider_unknown`` verdicts for that provider's
    entries. Any other exception is a bug and propagates.
    """


@runtime_checkable
class ProviderReadback(Protocol):
    """Read-back interface for one provider's books.

    Implementations return the provider's charge records for the window
    being reconciled, or raise :class:`ProviderUnavailableError`. They
    must not filter, aggregate, or correct the provider's amounts.
    """

    provider: str

    def fetch_charges(self) -> list[ProviderChargeRecord]: ...


# Fixed-point rendering is the ordinary provider spelling, but it costs
# one character per power of ten. Amounts whose fixed-point form would
# exceed this length render scientifically instead (see _render_amount).
# The limit sits far above any plausible money string, the widest
# legitimate rendering exercised in the tests is 30 characters, while
# capping a single rendered amount at ~4 KB however extreme an exponent
# a scaled read-back carries.
_MAX_FIXED_POINT_AMOUNT_CHARS = 4096


def _render_amount(amount: Decimal) -> str:
    """Render an exact scaled amount as a provider amount string.

    Fixed-point notation (``format(amount, "f")``) is the spelling
    providers use for ordinary amounts, so it is kept whenever it is
    short, read-back spellings like ``"5.000"`` must not change. But
    fixed point spends one character per power of ten, and
    :func:`_exact_product` deliberately admits exponents up to the
    decimal module's own limits: a compact input like ``1e20000000``
    scaled by ``1e20000000`` would render as a 40-million-character
    string of zeros, and a larger one as a multi-gigabyte string whose
    allocation raises MemoryError inside
    :meth:`FakeProvider.fetch_charges`, escaping
    :func:`run_reconciliation`, which converts only
    :class:`ProviderUnavailableError` into verdicts. A fail-closed
    module must not fail open at the rendering step.

    The fixed-point length is therefore computed from the Decimal's
    tuple, digit count plus the zeros the exponent implies, *before*
    anything is rendered; measuring the rendered string would allocate
    exactly the memory this guard exists to avoid. Past the limit the
    amount renders in scientific notation instead: the same value,
    exactly (:func:`_parse_amount` parses both spellings to the
    identical Decimal), in a handful of characters, and a spelling
    real providers themselves use for such amounts.
    """
    sign, digits, exponent = amount.as_tuple()
    if not isinstance(exponent, int):
        # Non-finite Decimals carry a string exponent marker instead.
        # _parse_amount rejects non-finite amounts upstream, so this is
        # unreachable for a parsed or exactly-multiplied amount; render
        # scientifically rather than guess a length.
        return format(amount, "e")
    digit_count = len(digits)
    if exponent >= 0:
        fixed_length = digit_count + exponent
    elif digit_count + exponent > 0:
        fixed_length = digit_count + 1  # the digits plus the decimal point
    else:
        fixed_length = 2 - exponent  # "0.", the leading zeros, the digits
    fixed_length += sign  # the "-" of a negative amount
    if fixed_length <= _MAX_FIXED_POINT_AMOUNT_CHARS:
        return format(amount, "f")
    return format(amount, "e")


class FakeProvider:
    """Deterministic in-memory provider for tests and offline runs.

    ``amount_scale`` multiplies every reported amount on read-back. It
    exists to simulate a provider that systematically mis-reports usage,
    e.g. ``amount_scale="0.5"`` is the Token Budgets A7 shape, a provider
    under-reporting by a factor of two, without any live provider call.
    ``available=False`` makes :meth:`fetch_charges` raise
    :class:`ProviderUnavailableError`, simulating an unreachable provider.
    """

    def __init__(
        self,
        provider: str,
        records: Iterable[ProviderChargeRecord] = (),
        *,
        available: bool = True,
        amount_scale: str | None = None,
    ) -> None:
        self.provider = provider
        self._records = list(records)
        self._available = available
        self._amount_scale = (
            _parse_amount(amount_scale, field="amount_scale")
            if amount_scale is not None
            else None
        )

    def fetch_charges(self) -> list[ProviderChargeRecord]:
        if not self._available:
            raise ProviderUnavailableError(
                f"fake provider {self.provider!r} is configured unavailable"
            )
        if self._amount_scale is None:
            return list(self._records)
        scaled: list[ProviderChargeRecord] = []
        for record in self._records:
            amount = _exact_product(record.amount_decimal, self._amount_scale)
            scaled.append(
                ProviderChargeRecord(
                    provider=record.provider,
                    provider_object_id=record.provider_object_id,
                    amount=_render_amount(amount),
                    status=record.status,
                )
            )
        return scaled


@dataclass(frozen=True)
class EntryVerdict:
    """The reconciliation verdict for exactly one entry.

    Exactly one side may be absent: a ``missing_at_gateway`` verdict is
    about a provider charge (``request_key_hash`` is ``None``), and a
    ``missing_at_provider`` / ``provider_unknown`` verdict is about a
    gateway entry (``provider_amount`` is ``None``).
    """

    verdict: Verdict
    provider: str
    detail: str
    request_key_hash: str | None = None
    provider_object_id: str | None = None
    gateway_amount: str | None = None
    provider_amount: str | None = None


@dataclass(frozen=True)
class ReconciliationReport:
    """All per-entry verdicts from one reconciliation run, plus counts.

    There is no ``passed`` / ``ok`` field, by design. Consumers read the
    roll-up counts and the individual verdicts; nothing in this report
    certifies the run as a whole.
    """

    verdicts: tuple[EntryVerdict, ...]
    non_charge_entries_skipped: int = 0
    providers_unavailable: tuple[str, ...] = ()

    def rollup(self) -> dict:
        """Count verdicts by verdict kind and by provider."""
        by_verdict: dict[str, int] = {}
        by_provider: dict[str, dict[str, int]] = {}
        for entry in self.verdicts:
            by_verdict[entry.verdict.value] = by_verdict.get(entry.verdict.value, 0) + 1
            per_provider = by_provider.setdefault(entry.provider, {})
            per_provider[entry.verdict.value] = (
                per_provider.get(entry.verdict.value, 0) + 1
            )
        return {
            "total_verdicts": len(self.verdicts),
            "by_verdict": by_verdict,
            "by_provider": by_provider,
            "non_charge_entries_skipped": self.non_charge_entries_skipped,
            "providers_unavailable": list(self.providers_unavailable),
        }

    def verdicts_for(self, verdict: Verdict) -> list[EntryVerdict]:
        return [entry for entry in self.verdicts if entry.verdict is verdict]


def reconcile_entries(
    gateway_entries: Iterable[GatewayLedgerEntry],
    provider_records: Iterable[ProviderChargeRecord],
    *,
    unavailable_providers: Iterable[str] = (),
    providers_read_ok: Iterable[str] = (),
) -> ReconciliationReport:
    """Reconcile gateway ledger entries against provider read-back records.

    Matching is by ``(provider, provider_object_id)``, the provider's own
    identifier is the only join key that cannot silently pair two different
    charges. Within one join key, committed provider records whose amount
    exactly equals a gateway entry's are allocated to that entry first, so
    consumption order cannot manufacture mismatches; whatever is left over
    on either side is then classified per entry. A gateway entry with no
    provider object id (or a blank one), or whose provider supplied no
    read-back, reconciles to ``provider_unknown``; a provider named in
    ``providers_read_ok`` supplied a read-back even when it returned zero
    records. Provider charge records left unmatched after every gateway
    entry is processed are ``missing_at_gateway``, including a second
    provider record with the same object id as a matched one, which is
    what a duplicated charge looks like in provider books. The exception
    is records of an unavailable provider: they are left unclassified,
    because their gateway entries already carry ``provider_unknown`` and
    ``missing_at_gateway`` would falsely claim no gateway entry exists.
    """
    unavailable = set(unavailable_providers)
    records_by_key: dict[tuple[str, str], list[ProviderChargeRecord]] = {}
    # A provider counts as seen when its read-back succeeded, including a
    # successful EMPTY read-back, which contributes no records. Deriving
    # "seen" from the records alone would grade every charge against an
    # empty-but-read provider as provider_unknown instead of
    # missing_at_provider.
    providers_seen: set[str] = set(providers_read_ok)
    for record in provider_records:
        providers_seen.add(record.provider)
        records_by_key.setdefault(
            (record.provider, record.provider_object_id), []
        ).append(record)

    charge_bearing: list[GatewayLedgerEntry] = []
    skipped = 0
    for entry in gateway_entries:
        if entry.is_charge_bearing:
            charge_bearing.append(entry)
        else:
            skipped += 1

    # Allocation happens in a fixed order that is a function of the books
    # alone, never of input order: gateway entries are processed sorted
    # by (join key, amount, request-key hash) and each key's candidate
    # records sorted committed-first, then by (amount, spelling, status).
    # Anything less leaves the report order-dependent in its details even
    # when its verdict counts are not, gateway 10 against provider
    # records [20, 30] would report provider_amount 20 or 30 depending on
    # read-back order, with the orphan holding the other amount, and two
    # gateway entries sharing a key would swap their paired amounts when
    # their input order swapped. Verdicts are still *emitted* in gateway
    # input order; only the allocation is sorted.
    def _allocation_order(indexed: tuple[int, GatewayLedgerEntry]) -> tuple:
        index, entry = indexed
        key = _join_key(entry, providers_seen=providers_seen, unavailable=unavailable)
        return (
            key if key is not None else ("", ""),
            entry.amount_decimal,
            entry.amount,
            entry.request_key_hash,
            entry.tool,
            index,
        )

    processing_order = [
        index for index, _ in sorted(enumerate(charge_bearing), key=_allocation_order)
    ]
    for candidates in records_by_key.values():
        candidates.sort(key=_candidate_sort_key)

    # Allocate committed, equal-amount pairs within each join key before
    # classifying remainders. Greedy in-order consumption would pair a
    # gateway entry with whatever record came first under its key, two
    # amount_mismatches for gateway [10, 20] against provider [20, 10],
    # or a PENDING record shadowing the committed one behind it. An exact
    # pair is unambiguous, so it is taken first; everything left over is
    # classified by the per-entry rules, unchanged.
    paired: dict[int, ProviderChargeRecord] = {}
    for index in processing_order:
        entry = charge_bearing[index]
        key = _join_key(entry, providers_seen=providers_seen, unavailable=unavailable)
        if key is None:
            continue
        candidates = records_by_key.get(key, [])
        for position, record in enumerate(candidates):
            if (
                record.is_committed_charge
                and record.amount_decimal == entry.amount_decimal
            ):
                paired[index] = candidates.pop(position)
                break

    verdicts_by_index: dict[int, EntryVerdict] = {}
    for index in processing_order:
        entry = charge_bearing[index]
        paired_record = paired.get(index)
        if paired_record is not None:
            verdicts_by_index[index] = _matched_verdict(entry, paired_record)
        else:
            verdicts_by_index[index] = _reconcile_gateway_entry(
                entry,
                records_by_key,
                providers_seen=providers_seen,
                unavailable=unavailable,
            )
    verdicts: list[EntryVerdict] = [
        verdicts_by_index[index] for index in range(len(charge_bearing))
    ]

    for (provider, object_id), records in sorted(records_by_key.items()):
        if provider in unavailable:
            # The provider's read-back failed, so its records, supplied
            # alongside the failure, e.g. by a second read-back object
            # under the same provider name, cannot be classified either.
            # The provider's gateway entries already carry
            # provider_unknown; grading these records missing_at_gateway
            # would claim no charge-bearing gateway entry exists, when
            # the truth is the provider could not be read.
            continue
        for record in records:
            if record.is_committed_charge:
                verdicts.append(
                    EntryVerdict(
                        verdict=Verdict.MISSING_AT_GATEWAY,
                        provider=provider,
                        request_key_hash=None,
                        provider_object_id=object_id,
                        provider_amount=record.amount,
                        detail=(
                            "provider books show a committed charge with no "
                            "corresponding charge-bearing gateway ledger entry"
                        ),
                    )
                )

    return ReconciliationReport(
        verdicts=tuple(verdicts),
        non_charge_entries_skipped=skipped,
        providers_unavailable=tuple(sorted(unavailable, key=_unavailable_sort_key)),
    )


def _candidate_sort_key(record: ProviderChargeRecord) -> tuple:
    """Fixed allocation order for the records under one join key:
    committed charges first (they are the charges the provider's books
    actually assert), then by amount value, spelling, and status, so
    two spellings of one amount and two records differing only in status
    still order deterministically."""
    return (
        0 if record.is_committed_charge else 1,
        record.amount_decimal,
        record.amount,
        record.status.value,
    )


def _unavailable_sort_key(name: str) -> tuple[int, str]:
    """Total order for the report's unavailable-provider names.

    The names are recorded verbatim from the adapters that failed,
    :func:`run_reconciliation` appends each adapter's raw ``provider``
    attribute, and adapter objects are not records, so no construction
    validation ever sees the name. A malformed adapter can therefore
    contribute a non-string name (``None`` when the name came out of a
    payload that omitted it), and plain ``sorted`` over a string name
    and ``None`` raises ``TypeError`` while the report is being
    assembled, losing every provider's verdicts over the *ordering
    of the failure list*. String names sort first, in plain string
    order (for an all-string input the key reduces to the name itself,
    so the ordering is exactly what plain ``sorted`` produced);
    non-string names sort after them by their string form. The report
    still carries the raw recorded names, only their order is made
    total.
    """
    if isinstance(name, str):
        return (0, name)
    return (1, str(name))


def _join_key(
    entry: GatewayLedgerEntry,
    *,
    providers_seen: set[str],
    unavailable: set[str],
) -> tuple[str, str] | None:
    """The ``(provider, provider_object_id)`` join key for an entry, or
    ``None`` when the entry cannot be joined to provider books: its
    provider was unavailable or supplied no read-back, or it carries no
    usable object id (missing or blank, a blank id would join on
    nothing). Mirrors the fail-closed guards in
    :func:`_reconcile_gateway_entry`, which distinguishes the cases for
    its detail strings."""
    if entry.provider in unavailable:
        return None
    if entry.provider_object_id is None or not entry.provider_object_id.strip():
        return None
    if entry.provider not in providers_seen:
        return None
    return (entry.provider, entry.provider_object_id)


def _matched_verdict(
    entry: GatewayLedgerEntry, record: ProviderChargeRecord
) -> EntryVerdict:
    return EntryVerdict(
        verdict=Verdict.MATCHED,
        provider=entry.provider,
        detail="gateway ledger and provider books agree on this charge",
        request_key_hash=entry.request_key_hash,
        provider_object_id=entry.provider_object_id,
        gateway_amount=entry.amount,
        provider_amount=record.amount,
    )


def _reconcile_gateway_entry(
    entry: GatewayLedgerEntry,
    records_by_key: dict[tuple[str, str], list[ProviderChargeRecord]],
    *,
    providers_seen: set[str],
    unavailable: set[str],
) -> EntryVerdict:
    if entry.provider in unavailable:
        return EntryVerdict(
            verdict=Verdict.PROVIDER_UNKNOWN,
            provider=entry.provider,
            detail="provider read-back was unavailable; the charge is unverified, not matched",
            request_key_hash=entry.request_key_hash,
            provider_object_id=entry.provider_object_id,
            gateway_amount=entry.amount,
        )
    if entry.provider_object_id is None or not entry.provider_object_id.strip():
        return EntryVerdict(
            verdict=Verdict.PROVIDER_UNKNOWN,
            provider=entry.provider,
            detail=(
                "gateway entry carries no provider object id, so it cannot "
                "be joined to provider books; the charge is unverified, not matched"
            ),
            request_key_hash=entry.request_key_hash,
            provider_object_id=entry.provider_object_id,
            gateway_amount=entry.amount,
        )
    if entry.provider not in providers_seen:
        return EntryVerdict(
            verdict=Verdict.PROVIDER_UNKNOWN,
            provider=entry.provider,
            detail="no read-back records were supplied for this provider",
            request_key_hash=entry.request_key_hash,
            provider_object_id=entry.provider_object_id,
            gateway_amount=entry.amount,
        )
    candidates = records_by_key.get((entry.provider, entry.provider_object_id))
    if not candidates:
        return EntryVerdict(
            verdict=Verdict.MISSING_AT_PROVIDER,
            provider=entry.provider,
            detail="no unpaired provider record remains with this object id",
            request_key_hash=entry.request_key_hash,
            provider_object_id=entry.provider_object_id,
            gateway_amount=entry.amount,
        )
    # Classify against a committed candidate when one remains. Exact
    # pairs were already allocated in reconcile_entries, so a committed
    # remainder necessarily disagrees on amount, and it, not whichever
    # non-committed record happens to sit first, is the charge the
    # provider's books actually assert. Popping positionally would make
    # the verdict depend on read-back order: [PENDING 10, CHARGED 20]
    # graded missing_at_provider (plus a missing_at_gateway orphan)
    # while the reversed order graded amount_mismatch, on identical
    # books.
    record = None
    for position, candidate in enumerate(candidates):
        if candidate.is_committed_charge:
            record = candidates.pop(position)
            break
    if record is None:
        record = candidates.pop(0)
    if not candidates:
        del records_by_key[(entry.provider, entry.provider_object_id)]
    if not record.is_committed_charge:
        return EntryVerdict(
            verdict=Verdict.MISSING_AT_PROVIDER,
            provider=entry.provider,
            detail=(
                f"provider record exists but its status is {record.status.value}, "
                "not a committed charge"
            ),
            request_key_hash=entry.request_key_hash,
            provider_object_id=entry.provider_object_id,
            gateway_amount=entry.amount,
            provider_amount=record.amount,
        )
    if record.amount_decimal != entry.amount_decimal:
        return EntryVerdict(
            verdict=Verdict.AMOUNT_MISMATCH,
            provider=entry.provider,
            detail=(
                f"provider reports {record.amount} for a charge the gateway "
                f"ledger records as {entry.amount}"
            ),
            request_key_hash=entry.request_key_hash,
            provider_object_id=entry.provider_object_id,
            gateway_amount=entry.amount,
            provider_amount=record.amount,
        )
    return _matched_verdict(entry, record)


def run_reconciliation(
    gateway_entries: Iterable[GatewayLedgerEntry],
    providers: Iterable[ProviderReadback],
) -> ReconciliationReport:
    """Fetch read-backs from each provider and reconcile against them.

    A provider that raises :class:`ProviderUnavailableError` contributes
    no records and is named in the report's ``providers_unavailable``; its
    gateway entries reconcile to ``provider_unknown``. The failure is
    surfaced as data, never raised away, and never converted into a match.
    A provider that returns successfully, even with an empty ledger,
    counts as read: its gateway entries reconcile against that (empty)
    ledger, so a charge the provider never saw is ``missing_at_provider``.

    A read-back whose records cannot be constructed at all, an adapter
    building records inside ``fetch_charges`` from raw provider data hits
    :func:`_parse_amount`'s ``ValueError`` on an amount that is not a
    finite decimal string (a JSON number, a bool, a garbled spelling),
    is likewise not a faithful read-back. It fails closed the same way:
    the provider is named unavailable and its entries grade
    ``provider_unknown``, rather than the ``ValueError`` escaping and
    killing a run whose other providers read fine.
    """
    records: list[ProviderChargeRecord] = []
    unavailable: list[str] = []
    providers_read_ok: list[str] = []
    for provider in providers:
        try:
            fetched = provider.fetch_charges()
        except (ProviderUnavailableError, ValueError):
            unavailable.append(provider.provider)
        else:
            if any(record.provider != provider.provider for record in fetched):
                # A read-back that names another provider in any record is
                # not a faithful read-back of this provider's books, and it
                # is not a read-back of the named provider either, no
                # read-back object for that provider was supplied. Counting
                # it as read would grade the foreign provider's charges
                # matched on the strength of books nobody fetched from it,
                # so the whole read-back fails closed as unavailable.
                unavailable.append(provider.provider)
            else:
                providers_read_ok.append(provider.provider)
                records.extend(fetched)
    return reconcile_entries(
        gateway_entries,
        records,
        unavailable_providers=unavailable,
        providers_read_ok=providers_read_ok,
    )
