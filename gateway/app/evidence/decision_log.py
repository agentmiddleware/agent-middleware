"""Permit decision log: Phase 0 of the AMW evidence roadmap.

One structured record per governed invoke decision, so permit behaviour can
be *measured* (roadmap Phase 1) instead of asserted. This module is additive:
it is not wired into the gateway invoke hot path. Callers construct a
:class:`PermitDecisionRecord`, append it to a writer, and use
:func:`rollup_decisions` for counts by decision and reason code.

Reason codes follow the namespaced taxonomy proposed in
``docs/research/evidence-roadmap-2026-12-14.md`` and the Dec 13 reason-code
inventory: one code, one cause, one charge state. Charge and retry semantics
travel as data (``charge_state`` / ``retry`` / ``replayed``) so a consumer
never has to infer them from a transport code. In particular
``outcome.delivery_uncertain`` (charged, never retry) is distinguishable
from retryable denials by its fields alone.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Iterable


class Decision(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    FAIL_CLOSED = "fail_closed"


class ChargeState(str, Enum):
    NOT_CHARGED = "not_charged"
    CHARGED = "charged"
    REFUNDED = "refunded"
    CHARGE_RETAINED = "charge_retained"
    UNKNOWN = "unknown"


class RetryDirective(str, Enum):
    SAME_KEY = "same_key"
    NEW_KEY = "new_key"
    WAIT = "wait"
    NEVER = "never"


#: Always applied with fullmatch: a plain match against this $-anchored
#: pattern would still accept a trailing newline ($ matches just before
#: it), letting a code past validation that exact comparisons then miss.
_REASON_CODE_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")

#: The one outcome whose charge/retry semantics must never be guessed from a
#: shared transport code: the call was charged and must never be retried.
DELIVERY_UNCERTAIN_REASON = "outcome.delivery_uncertain"


@dataclass(frozen=True)
class PermitDecisionRecord:
    """A single permit decision, as logged at decision time.

    ``request_key_hash`` is a hash of the caller's request (idempotency) key;
    the raw key is never stored. ``payload_hash`` likewise binds the record
    to the exact payload that was decided on, without storing its content.
    """

    permit_id: str
    tool: str
    request_key_hash: str
    decision: Decision
    reason_code: str
    charge_state: ChargeState
    retry: RetryDirective
    replayed: bool = False
    spend_before: str | None = None
    spend_after: str | None = None
    permit_expiry: str | None = None
    payload_hash: str | None = None
    trace_id: str | None = None
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def __post_init__(self) -> None:
        if not _REASON_CODE_RE.fullmatch(self.reason_code):
            raise ValueError(
                "reason_code must be namespaced (e.g. 'permit.expired'), "
                f"got {self.reason_code!r}"
            )
        if self.is_delivery_uncertain and (
            self.charge_state is not ChargeState.CHARGE_RETAINED
            or self.retry is not RetryDirective.NEVER
        ):
            raise ValueError(
                "outcome.delivery_uncertain must carry charge_state="
                "charge_retained and retry=never: it is a charged outcome "
                "that must never be retried"
            )

    @property
    def is_delivery_uncertain(self) -> bool:
        return self.reason_code == DELIVERY_UNCERTAIN_REASON

    def to_dict(self) -> dict:
        data = asdict(self)
        data["decision"] = self.decision.value
        data["charge_state"] = self.charge_state.value
        data["retry"] = self.retry.value
        return data

    @classmethod
    def from_dict(cls, data: dict) -> PermitDecisionRecord:
        # Strict on `replayed`: it is a measured field (the roll-up
        # counts it), and bool("false") is True, a loose coercion
        # would silently flip hand-edited JSONL from false to true and
        # inflate the replay count. Only a real boolean (or absence,
        # for records written before the field existed) is accepted.
        replayed = data.get("replayed", False)
        if not isinstance(replayed, bool):
            raise ValueError(f"replayed must be a boolean, got {replayed!r}")
        return cls(
            permit_id=data["permit_id"],
            tool=data["tool"],
            request_key_hash=data["request_key_hash"],
            decision=Decision(data["decision"]),
            reason_code=data["reason_code"],
            charge_state=ChargeState(data["charge_state"]),
            retry=RetryDirective(data["retry"]),
            replayed=replayed,
            spend_before=data.get("spend_before"),
            spend_after=data.get("spend_after"),
            permit_expiry=data.get("permit_expiry"),
            payload_hash=data.get("payload_hash"),
            trace_id=data.get("trace_id"),
            timestamp=data.get("timestamp") or datetime.now(timezone.utc).isoformat(),
        )


class InMemoryDecisionLog:
    """Process-local decision log; the reference writer for tests/tools."""

    def __init__(self) -> None:
        self._records: list[PermitDecisionRecord] = []

    def append(self, record: PermitDecisionRecord) -> None:
        self._records.append(record)

    def records(self) -> list[PermitDecisionRecord]:
        return list(self._records)


class JsonlDecisionLog:
    """Append-only JSON-lines decision log on disk."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)

    def append(self, record: PermitDecisionRecord) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record.to_dict(), sort_keys=True) + "\n")

    def records(self) -> list[PermitDecisionRecord]:
        if not self._path.exists():
            return []
        out: list[PermitDecisionRecord] = []
        for line in self._path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                out.append(PermitDecisionRecord.from_dict(json.loads(line)))
        return out


def rollup_decisions(records: Iterable[PermitDecisionRecord]) -> dict:
    """Count records by decision, reason code, and charge state.

    The roll-up is the Phase 1 study's raw material: denial mix, fail-closed
    rate, and how often the charged/never-retry outcome occurs.
    """
    by_decision: dict[str, int] = {}
    by_reason_code: dict[str, int] = {}
    by_charge_state: dict[str, int] = {}
    total = 0
    replays = 0
    delivery_uncertain = 0
    for record in records:
        total += 1
        by_decision[record.decision.value] = (
            by_decision.get(record.decision.value, 0) + 1
        )
        by_reason_code[record.reason_code] = (
            by_reason_code.get(record.reason_code, 0) + 1
        )
        by_charge_state[record.charge_state.value] = (
            by_charge_state.get(record.charge_state.value, 0) + 1
        )
        if record.replayed:
            replays += 1
        if record.is_delivery_uncertain:
            delivery_uncertain += 1
    return {
        "total": total,
        "by_decision": by_decision,
        "by_reason_code": by_reason_code,
        "by_charge_state": by_charge_state,
        "replays": replays,
        "delivery_uncertain": delivery_uncertain,
    }
