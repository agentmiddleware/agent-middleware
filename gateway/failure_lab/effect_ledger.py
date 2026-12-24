"""The independent effect ledger: ground truth for what the downstream did.

This is a plain SQLite file owned by the simulated business tool. It is
deliberately **not** the gateway database, not a table in it, and not reachable
through any gateway API. When a scenario reports "downstream executions: 2",
that number is a ``COUNT(*)`` over this file.

Two properties are load-bearing:

* ``effects`` is append-only and **duplicate-tolerant**. A second execution of
  the same business operation is a second row. Nothing here hides a duplicate
  behind a uniqueness constraint; a constraint would turn the thing being
  measured into a silent no-op.
* Every write is committed with ``synchronous=FULL`` before the tool answers,
  so a downstream crash immediately after execution still leaves the row.

``native_results`` is separate: it is the *tool's* own idempotency store,
used only by configurations that model a correctly built downstream. It is
kept in the same file so a downstream restart preserves it, which is what a
real system of record would do.
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from collections.abc import Callable


@dataclass(frozen=True)
class EffectRecord:
    effect_id: str
    operation_id: str
    request_id: str
    idempotency_key: str
    amount: int
    currency: str
    customer_id: str
    payment_id: str
    executed_at: str
    worker_pid: int
    configuration: str
    #: Ordinal of this execution for its operation_id (1 = first execution).
    execution_ordinal: int

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


#: ``effect_fate`` values for :meth:`EffectLedger.execute`. Only the fault
#: layer passes them; a normal call leaves the fate unset.
#:
#: ``uncommitted``: the tool builds its normal success result, then the whole
#: transaction rolls back. No effect row and no stored result survive, so the
#: caller is told "succeeded" about an effect that does not exist.
EFFECT_FATE_UNCOMMITTED = "uncommitted"
#: ``result_only``: the tool stores its success result in ``native_results``
#: but never writes the effect row. A later same payload call replays that
#: stored success, so a replay vouches for an original that never landed.
#: Without native idempotency there is no store, and this behaves like
#: ``uncommitted``.
EFFECT_FATE_RESULT_ONLY = "result_only"
EFFECT_FATES = frozenset({EFFECT_FATE_UNCOMMITTED, EFFECT_FATE_RESULT_ONLY})


class NativeConflictError(Exception):
    """The same native key was presented with a different payload.

    The native key is the business ``operation_id`` by default, or the
    forwarded request key under the ``request_key`` scope; ``code`` names
    which, so a caller can tell the two refusals apart.
    """

    code = "operation_id_reused_with_different_payload"

    def __init__(self, native_key: str, *, code: str | None = None) -> None:
        if code is not None:
            self.code = code
        super().__init__(f"{self.code}: {native_key}")
        self.operation_id = native_key


class CapturedAmountExceededError(Exception):
    """A refund would take the payment past the amount captured for it.

    The balance invariant a payment processor enforces on its own: a refund
    can return at most the unrefunded part of the charge. It is checked in the
    same transaction as the effect insert, so two concurrent refunds cannot
    both pass it.
    """

    code = "refund_exceeds_unrefunded_amount"

    def __init__(self, payment_id: str, *, captured: int, refunded: int) -> None:
        super().__init__(
            f"{self.code}: {payment_id} captured {captured}, already refunded "
            f"{refunded}"
        )
        self.payment_id = payment_id
        self.captured = captured
        self.refunded = refunded


@dataclass(frozen=True)
class ExecutionOutcome:
    """What one call to :meth:`EffectLedger.execute` did."""

    #: The committed effect row, or ``None`` when a prior result was replayed
    #: or an injected ``effect_fate`` kept the row from being written.
    record: EffectRecord | None
    replayed: bool
    result: dict[str, Any]


class EffectLedger:
    """Durable, duplicate-visible record of downstream executions."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    # -- connection -------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 10000")
        connection.execute("PRAGMA synchronous = FULL")
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS effects (
                    row_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    effect_id TEXT NOT NULL UNIQUE,
                    operation_id TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    amount INTEGER NOT NULL,
                    currency TEXT NOT NULL,
                    customer_id TEXT NOT NULL,
                    payment_id TEXT NOT NULL,
                    executed_at TEXT NOT NULL,
                    worker_pid INTEGER NOT NULL,
                    configuration TEXT NOT NULL
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS ix_effects_operation "
                "ON effects (operation_id)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS native_results (
                    operation_id TEXT PRIMARY KEY,
                    request_fingerprint TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )

    # -- effects ----------------------------------------------------------

    def execute(
        self,
        *,
        operation_id: str,
        request_id: str,
        idempotency_key: str,
        amount: int,
        currency: str,
        customer_id: str,
        payment_id: str,
        configuration: str,
        native_fingerprint: str | None = None,
        make_result: Callable[[EffectRecord], dict[str, Any]] | None = None,
        effect_fate: str | None = None,
        native_key: str | None = None,
        native_conflict_code: str | None = None,
        captured_amount: int | None = None,
    ) -> ExecutionOutcome:
        """Execute one business operation and commit the effect row.

        With ``native_fingerprint`` set, the tool behaves like a correctly
        built downstream: the lookup of a prior result, the effect insert, and
        the result store happen in **one** ``BEGIN IMMEDIATE`` transaction, so
        two concurrent requests for the same operation cannot both execute.
        A prior result with a different fingerprint is a conflict, never a
        silent second execution. Without it the tool is naive: every request
        is a new effect.

        ``native_key`` is what the native lookup is keyed on: the
        ``operation_id`` when it is not given, or, for a downstream shaped like
        a payment provider's documented API, the forwarded request key. The
        ``native_results`` column keeps its historical name, ``operation_id``,
        but holds that native key.

        ``captured_amount``, when set, is the processor's balance invariant for
        ``payment_id``: a refund that would take the effects already committed
        for the payment past it raises :class:`CapturedAmountExceededError`. A
        native replay is answered first, as a processor answers a repeated key
        before it looks at the balance.

        ``effect_fate`` is set only by an injected fault (see
        :data:`EFFECT_FATES`). It changes what is durable, never what the
        caller is told: the result is built exactly as for a real execution.
        """
        if effect_fate is not None and effect_fate not in EFFECT_FATES:
            raise ValueError(f"unknown effect_fate {effect_fate!r}")
        write_effect = effect_fate is None
        keep_result = effect_fate != EFFECT_FATE_UNCOMMITTED
        effect_id = f"effect_{uuid.uuid4().hex[:12]}"
        executed_at = _utc_now_iso()
        pid = os.getpid()
        lookup_key = native_key if native_key is not None else operation_id
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                if native_fingerprint is not None:
                    prior = connection.execute(
                        "SELECT request_fingerprint, result_json FROM native_results "
                        "WHERE operation_id = ?",
                        (lookup_key,),
                    ).fetchone()
                    if prior is not None:
                        if prior["request_fingerprint"] != native_fingerprint:
                            raise NativeConflictError(
                                lookup_key, code=native_conflict_code
                            )
                        connection.execute("COMMIT")
                        return ExecutionOutcome(
                            record=None,
                            replayed=True,
                            result=json.loads(prior["result_json"]),
                        )
                if captured_amount is not None:
                    refunded = connection.execute(
                        "SELECT COALESCE(SUM(amount), 0) FROM effects "
                        "WHERE payment_id = ?",
                        (payment_id,),
                    ).fetchone()[0]
                    if int(refunded) + amount > captured_amount:
                        raise CapturedAmountExceededError(
                            payment_id,
                            captured=captured_amount,
                            refunded=int(refunded),
                        )
                if write_effect:
                    connection.execute(
                        """
                    INSERT INTO effects (
                        effect_id, operation_id, request_id, idempotency_key,
                        amount, currency, customer_id, payment_id, executed_at,
                        worker_pid, configuration
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                        (
                            effect_id,
                            operation_id,
                            request_id,
                            idempotency_key,
                            amount,
                            currency,
                            customer_id,
                            payment_id,
                            executed_at,
                            pid,
                            configuration,
                        ),
                    )
                ordinal = connection.execute(
                    "SELECT COUNT(*) FROM effects WHERE operation_id = ?",
                    (operation_id,),
                ).fetchone()[0]
                if not write_effect:
                    # The ordinal this execution would have had, so the
                    # result looks exactly like a real first execution.
                    ordinal += 1
                record = EffectRecord(
                    effect_id=effect_id,
                    operation_id=operation_id,
                    request_id=request_id,
                    idempotency_key=idempotency_key,
                    amount=amount,
                    currency=currency,
                    customer_id=customer_id,
                    payment_id=payment_id,
                    executed_at=executed_at,
                    worker_pid=pid,
                    configuration=configuration,
                    execution_ordinal=int(ordinal),
                )
                result = make_result(record) if make_result else record.as_dict()
                if native_fingerprint is not None and keep_result:
                    connection.execute(
                        "INSERT INTO native_results "
                        "(operation_id, request_fingerprint, result_json, created_at) "
                        "VALUES (?, ?, ?, ?)",
                        (
                            lookup_key,
                            native_fingerprint,
                            json.dumps(result, sort_keys=True),
                            executed_at,
                        ),
                    )
                connection.execute("COMMIT" if keep_result else "ROLLBACK")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
        return ExecutionOutcome(
            record=record if write_effect else None,
            replayed=False,
            result=result,
        )

    def effects(self, operation_id: str | None = None) -> list[EffectRecord]:
        sql = (
            "SELECT effect_id, operation_id, request_id, idempotency_key, amount, "
            "currency, customer_id, payment_id, executed_at, worker_pid, "
            "configuration FROM effects"
        )
        params: tuple[Any, ...] = ()
        if operation_id is not None:
            sql += " WHERE operation_id = ?"
            params = (operation_id,)
        sql += " ORDER BY row_id"
        with self._connect() as connection:
            rows = connection.execute(sql, params).fetchall()
        ordinals: dict[str, int] = {}
        records: list[EffectRecord] = []
        for row in rows:
            ordinals[row["operation_id"]] = ordinals.get(row["operation_id"], 0) + 1
            records.append(
                EffectRecord(
                    effect_id=row["effect_id"],
                    operation_id=row["operation_id"],
                    request_id=row["request_id"],
                    idempotency_key=row["idempotency_key"],
                    amount=int(row["amount"]),
                    currency=row["currency"],
                    customer_id=row["customer_id"],
                    payment_id=row["payment_id"],
                    executed_at=row["executed_at"],
                    worker_pid=int(row["worker_pid"]),
                    configuration=row["configuration"],
                    execution_ordinal=ordinals[row["operation_id"]],
                )
            )
        return records

    def execution_count(self, operation_id: str | None = None) -> int:
        sql = "SELECT COUNT(*) FROM effects"
        params: tuple[Any, ...] = ()
        if operation_id is not None:
            sql += " WHERE operation_id = ?"
            params = (operation_id,)
        with self._connect() as connection:
            return int(connection.execute(sql, params).fetchone()[0])

    def snapshot(self) -> list[dict[str, Any]]:
        """The PRD's ledger shape: one entry per effect with its execution count.

        Counts and rows come from one read. A second read can contain an
        operation the first read never counted, and the snapshot would then
        raise or mix two moments.
        """
        records = self.effects()
        counts: dict[str, int] = {}
        for record in records:
            counts[record.operation_id] = counts.get(record.operation_id, 0) + 1
        return [
            {
                "effect_id": record.effect_id,
                "operation_id": record.operation_id,
                "amount": record.amount,
                "currency": record.currency,
                "executed_at": record.executed_at,
                "execution_count": counts[record.operation_id],
                "execution_ordinal": record.execution_ordinal,
                "request_id": record.request_id,
                "idempotency_key": record.idempotency_key,
                "worker_pid": record.worker_pid,
                "configuration": record.configuration,
            }
            for record in records
        ]

    def reset(self) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM effects")
            connection.execute("DELETE FROM native_results")


__all__ = [
    "CapturedAmountExceededError",
    "EffectLedger",
    "EffectRecord",
    "ExecutionOutcome",
    "NativeConflictError",
]
