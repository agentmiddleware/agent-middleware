"""Governed execution of OpenAI tool calls through the trust plane.

Application approvals
---------------------
Use run_approved for operations whose issuer owns the identity and payload.
Only run and run_all treat the transcript as the source of identity.

Transcript identity
-------------------
OpenAI assigns every tool call an id (``call_…``) once, and that id lives in
the conversation transcript the application already persists. A retry of the
same tool call — after a dropped connection, a crashed worker, a resumed run —
therefore carries the same id. That is exactly the property the trust plane's
``Idempotency-Key`` exists to capture, so this runner derives the key from the
id (``oai-<tool_call.id>``) instead of minting one per attempt.

The derivation is written to an :class:`OperationKeyStore` *before* the first
network call, so the key survives a crash between "the model asked" and "the
receipt came back". A tool call without an id is refused, never given a fresh
UUID: a fresh key would turn the retry into a second charged action — the same
failure the trust plane refuses on its side as ``invalid_idempotency_key``.

Permits
-------
One permit per (run, tool). Its idempotency key is ``oai-permit-<run>-<tool>``
and the complete permit request is recorded in the store before the permit
request goes out, so any later attempt — a retry after a crash, or the next
tool call in a resumed process — re-sends the identical request and the server
replays the permit instead of rejecting a fresh timestamp under the same key.

The arguments are part of the saved record. A retry whose JSON arguments are
not the same object is refused before any network call. Comparison uses
canonical JSON text, because Python treats ``True == 1``. A receipt is kept
only when its wallet, tool, permit, and receipt id match the call.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from b2a_sdk.errors import APIError, DeliveryUncertainError, TransportError
from b2a_sdk.models import InvocationResult, PermitRequest, Receipt
from filelock import FileLock

from .client import B2AClient

#: The trust plane stores a client key verbatim in a 128-character column and
#: ``b2a_sdk`` enforces the same bound before sending. Checked here so a
#: pathological tool-call id fails before any record is written.
MAX_IDEMPOTENCY_KEY_LENGTH = 128
_APPROVAL_PAUSES = ("human_approval_pending", "human_approval_unavailable")
_OPERATION_KEY_PREFIX = "oai-"
_PERMIT_KEY_PREFIX = "oai-permit-"
_FUNCTION_NAME_INVALID = re.compile(r"[^a-zA-Z0-9_-]")


def _validate_identifier(value: str, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-blank string")
    if not value.isascii() or not value.isprintable() or value.strip() != value:
        raise ValueError(f"{label} must be printable ASCII with no surrounding whitespace")
    if len(value) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise ValueError(f"{label} is too long (limit {MAX_IDEMPOTENCY_KEY_LENGTH} characters)")
    return value


def _credit_amount_is_issuable(amount: Decimal) -> bool:
    """A permit budget the trust plane will accept.

    Creation rejects zero, negative, and amounts Numeric(20, 8) cannot store
    without rounding. Snapshotting one of those would stick the failure to
    this run and tool, because retries resend the saved request.
    """
    return (
        amount.is_finite()
        and Decimal(0) < amount < Decimal(1000000000000)
        and Decimal(f"{float(amount):.8f}") == amount
    )


def _canonical_arguments_json(arguments: Mapping[str, Any]) -> str:
    """Stable JSON text for one tool call's arguments.

    Key order and insignificant whitespace are the same action. Python
    equality is not: ``True == 1`` and ``1 == 1.0`` would hide a different body.
    """
    try:
        encoded = json.dumps(
            arguments,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise TypeError("tool call arguments must be JSON-serializable") from exc
    parsed = json.loads(encoded)
    if not isinstance(parsed, dict):
        raise TypeError("tool call arguments must be a JSON object")
    return encoded


# ── Tool calls ───────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ToolCall:
    """One tool call as the model emitted it, in a shape-independent form."""

    id: str
    name: str
    arguments: dict[str, Any]


def _field(obj: Any, name: str) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name)
    return getattr(obj, name, None)


def _parse_arguments(raw: Any) -> dict[str, Any]:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str):
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise TypeError("tool call arguments must decode to a JSON object")
        return parsed
    raise TypeError("tool call arguments must be a JSON object or a JSON string")


def normalize_tool_call(tool_call: Any) -> ToolCall:
    """Accept the shapes OpenAI emits and return one :class:`ToolCall`.

    * Chat Completions ``tool_calls[i]``: ``id`` plus ``function.name`` and
      ``function.arguments`` (a JSON string). Objects or dicts.
    * Responses API / Agents SDK ``function_call`` items: ``call_id``,
      ``name``, ``arguments``. Here ``id`` is the *item* id (``fc_…``), not
      the call id, so it is deliberately not used as the operation identity.

    The id is the operation identity, so it must be present, printable, and
    short enough to fit the trust plane's key column once prefixed.
    """
    function = _field(tool_call, "function")
    if function is not None:
        call_id = _field(tool_call, "id")
        name = _field(function, "name")
        arguments = _field(function, "arguments")
    else:
        call_id = _field(tool_call, "call_id")
        name = _field(tool_call, "name")
        arguments = _field(tool_call, "arguments")

    if not isinstance(call_id, str) or not call_id.strip():
        raise ValueError(
            "tool call has no id: the model's tool_call.id is the operation identity "
            "and this runner never invents one"
        )
    operation_key_for(call_id)
    if not isinstance(name, str) or not name.strip():
        raise ValueError("tool call has no function name")
    return ToolCall(id=call_id, name=name, arguments=_parse_arguments(arguments))


def operation_key_for(tool_call_id: str) -> str:
    """The trust plane ``Idempotency-Key`` for one OpenAI tool call."""
    _validate_identifier(tool_call_id, "tool call id")
    return _validate_identifier(
        f"{_OPERATION_KEY_PREFIX}{tool_call_id}", "operation idempotency key"
    )


def function_name_for(tool_name: str) -> str:
    """OpenAI function names are ``[a-zA-Z0-9_-]{1,64}``; MCP names may carry dots."""
    if not isinstance(tool_name, str) or not tool_name.strip():
        raise ValueError("tool name must be a non-blank string")
    return _FUNCTION_NAME_INVALID.sub("_", tool_name)[:64]


# ── Durable records ──────────────────────────────────────────────────────────


@dataclass(slots=True)
class OperationRecord:
    """What must survive a crash for a tool call to be retried as one action.

    ``arguments_json`` is the canonical JSON object for this call. It is
    absent on records written before argument snapshots existed.
    """

    tool_call_id: str
    tool_name: str
    idempotency_key: str
    permit_idempotency_key: str
    permit_id: str | None = None
    receipt_id: str | None = None
    wallet_id: str | None = None
    arguments_json: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> OperationRecord:
        return cls(**{k: data.get(k) for k in cls.__dataclass_fields__})  # type: ignore[arg-type]


@dataclass(slots=True)
class PermitRecord:
    """The permit request a (run, tool) pair sends, fixed before it is sent.

    The server hashes the whole permit body under the idempotency key. The
    JSON-safe snapshot fixes its wallet, budget, scopes, and expiry across
    retries, even if a resumed runner has different configuration.
    """

    permit_idempotency_key: str
    tool_name: str
    expires_at: str
    permit_id: str | None = None
    request_payload: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PermitRecord:
        return cls(**{k: data.get(k) for k in cls.__dataclass_fields__})  # type: ignore[arg-type]


class OperationKeyStore(Protocol):
    """Persistence for operation and permit records."""

    def get_operation(self, tool_call_id: str) -> OperationRecord | None: ...

    def put_operation(self, record: OperationRecord) -> None: ...

    def get_permit(self, permit_idempotency_key: str) -> PermitRecord | None: ...

    def put_permit(self, record: PermitRecord) -> None: ...


@dataclass(frozen=True, slots=True)
class ApprovedOperation:
    """Trusted application input. Capture the approved JSON before model execution."""

    principal: str
    provider_target: str
    business_operation_id: str
    wallet_id: str
    tool_name: str
    arguments: Mapping[str, Any] = field(repr=False, compare=False)
    intent_id: str | None = None
    outcome_contract: str | None = None
    arguments_json: str = field(init=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "arguments_json", _canonical_arguments_json(self.arguments))


@dataclass(frozen=True, slots=True)
class ApprovedRecord:
    """Immutable request plus progress. No grant, credentials or response body."""

    principal: str
    provider_target: str
    business_operation_id: str
    wallet_id: str
    tool_name: str
    arguments_json: str = field(repr=False)
    intent_id: str | None
    permit_request_json: str
    permit_idempotency_key: str
    idempotency_key: str
    permit_id: str | None
    dispatch_started: bool
    receipt_id: str | None
    outcome: str | None
    retry_reason: str | None = None

    def __post_init__(self) -> None:
        # Deserializing interrupted or malformed progress must never turn
        # an attempted dispatch into a fresh permit or an unstarted call.
        for value in (self.permit_id, self.receipt_id, self.outcome):
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError("invalid approved operation progress")
        if (
            type(self.dispatch_started) is not bool
            or (self.dispatch_started and not self.permit_id)
            or (self.receipt_id is not None and not self.dispatch_started)
            or (self.receipt_id is None) != (self.outcome is None)
            or (
                self.retry_reason is not None
                and (
                    self.retry_reason not in (*_APPROVAL_PAUSES, "permit_expired")
                    or self.receipt_id is not None
                    or not self.dispatch_started
                )
            )
        ):
            raise ValueError("inconsistent approved operation progress")

    def initial(self) -> ApprovedRecord:
        return replace(
            self,
            permit_id=None,
            dispatch_started=False,
            receipt_id=None,
            outcome=None,
            retry_reason=None,
        )


@dataclass(frozen=True, slots=True)
class RecoveryRequired:
    """Stop execution. Reconcile the original operation outside the model loop."""

    reason: str
    record: ApprovedRecord | None = None


@runtime_checkable
class ApprovedOperationStore(OperationKeyStore, Protocol):
    """Additional atomic operations required only for application-owned calls."""

    def get_approved(self, business_operation_id: str) -> ApprovedRecord | None: ...

    def reserve_approved(self, candidate: ApprovedRecord) -> ApprovedRecord:
        """Insert if absent and return the winning snapshot in one transaction."""
        ...

    def advance_approved(self, expected: ApprovedRecord, updated: ApprovedRecord) -> bool:
        """Compare and swap progress only. A stale writer must return False."""
        ...


class InMemoryOperationKeyStore:
    """Process-local store: fine for tests and for runs that never resume."""

    def __init__(self) -> None:
        self._operations: dict[str, dict[str, Any]] = {}
        self._permits: dict[str, dict[str, Any]] = {}

    def get_operation(self, tool_call_id: str) -> OperationRecord | None:
        raw = self._operations.get(tool_call_id)
        return OperationRecord.from_dict(raw) if raw else None

    def put_operation(self, record: OperationRecord) -> None:
        self._operations[record.tool_call_id] = record.to_dict()

    def get_permit(self, permit_idempotency_key: str) -> PermitRecord | None:
        raw = self._permits.get(permit_idempotency_key)
        return PermitRecord.from_dict(raw) if raw else None

    def put_permit(self, record: PermitRecord) -> None:
        self._permits[record.permit_idempotency_key] = record.to_dict()


class JsonFileOperationKeyStore:
    """Serialize local writers and atomically replace the JSON snapshot."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self._path = Path(path)

    def _write_lock(self) -> FileLock:
        # Lock a stable sibling. The data file itself changes inode on replace.
        self._path.parent.mkdir(parents=True, exist_ok=True)
        return FileLock(f"{self._path}.lock", timeout=10, fallback_to_soft=False)

    def _load(self) -> dict[str, dict[str, Any]]:
        if not self._path.exists():
            return {"operations": {}, "permits": {}}
        data = json.loads(self._path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise TypeError(f"{self._path}: operation key store must be a JSON object")
        data.setdefault("operations", {})
        data.setdefault("permits", {})
        return data

    def _save(self, data: dict[str, dict[str, Any]]) -> None:
        fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=self._path.name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self._path)
            if os.name == "posix":
                # Persist the directory entry as well as the new file.
                parent = os.open(self._path.parent, os.O_RDONLY)
                try:
                    os.fsync(parent)
                finally:
                    os.close(parent)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def get_operation(self, tool_call_id: str) -> OperationRecord | None:
        raw = self._load()["operations"].get(tool_call_id)
        return OperationRecord.from_dict(raw) if raw else None

    def put_operation(self, record: OperationRecord) -> None:
        self._put("operations", record.tool_call_id, record.to_dict())

    def get_permit(self, permit_idempotency_key: str) -> PermitRecord | None:
        raw = self._load()["permits"].get(permit_idempotency_key)
        return PermitRecord.from_dict(raw) if raw else None

    def put_permit(self, record: PermitRecord) -> None:
        self._put("permits", record.permit_idempotency_key, record.to_dict())

    def get_approved(self, business_operation_id: str) -> ApprovedRecord | None:
        records = self._load().get("approved_operations", {})
        if business_operation_id not in records:
            return None
        return ApprovedRecord(**records[business_operation_id])

    def reserve_approved(self, candidate: ApprovedRecord) -> ApprovedRecord:
        # Scope the file to one issuer. A changed principal or target must
        # conflict with the saved approval even though it derives a new key.
        with self._write_lock():
            data = self._load()
            records = data.setdefault("approved_operations", {})
            key = candidate.business_operation_id
            if key in records:
                return ApprovedRecord(**records[key])
            records[key] = asdict(candidate)
            self._save(data)
            return candidate

    def advance_approved(self, expected: ApprovedRecord, updated: ApprovedRecord) -> bool:
        if (
            expected.initial() != updated.initial()
            or (expected.permit_id and expected.permit_id != updated.permit_id)
            or (expected.dispatch_started and not updated.dispatch_started)
            or expected.receipt_id is not None
        ):
            raise ValueError("cannot change an approved request or reverse progress")
        with self._write_lock():
            data = self._load()
            records = data["approved_operations"]
            key = expected.business_operation_id
            # Apply the same field defaults on both sides of the comparison.
            if key not in records or ApprovedRecord(**records[key]) != expected:
                return False
            records[key] = asdict(updated)
            self._save(data)
            return True

    def _put(self, section: str, key: str, snapshot: dict[str, Any]) -> None:
        with self._write_lock():
            data = self._load()
            if key in data[section]:
                # Only provider-assigned IDs can advance after the first write.
                # A stale writer cannot erase them or replace the original request.
                previous = data[section][key]
                if not isinstance(previous, dict):
                    raise TypeError(f"{self._path}: stored record must be a JSON object")
                for field, value in snapshot.items():
                    saved = previous.get(field)
                    if field in {"permit_id", "receipt_id"}:
                        if saved is None:
                            continue
                        if value is None:
                            snapshot[field] = saved
                            continue
                    if saved != value:
                        raise ValueError("snapshot changed concurrently; retry from the store")
            data[section][key] = snapshot
            self._save(data)


# ── Results ──────────────────────────────────────────────────────────────────


@dataclass(slots=True)
class GovernedToolResult:
    """The governed outcome of one tool call, ready to hand back to the model."""

    tool_call_id: str
    tool_name: str
    idempotency_key: str
    result: InvocationResult

    @property
    def receipt(self) -> Receipt:
        return self.result.receipt

    def output_payload(self) -> dict[str, Any]:
        receipt = self.result.receipt
        return {
            "content": self.result.content,
            "structured_content": self.result.structured_content,
            "receipt": {
                "receipt_id": receipt.receipt_id,
                "outcome": receipt.outcome,
                "credits_charged": str(receipt.credits_charged),
                "signature": receipt.signature,
                "signature_key_id": receipt.signature_key_id,
            },
            "idempotency_key": self.idempotency_key,
        }

    def as_tool_message(self) -> dict[str, Any]:
        """Chat Completions: the ``role: tool`` message answering the tool call."""
        return {
            "role": "tool",
            "tool_call_id": self.tool_call_id,
            "content": json.dumps(self.output_payload()),
        }

    def as_function_call_output(self) -> dict[str, Any]:
        """Responses API / Agents SDK: the ``function_call_output`` item."""
        return {
            "type": "function_call_output",
            "call_id": self.tool_call_id,
            "output": json.dumps(self.output_payload()),
        }


# ── Runner ───────────────────────────────────────────────────────────────────


def _contains_credentials(value: Any) -> bool:
    """Reject common secret fields even in nested tool arguments."""
    if isinstance(value, dict):
        return any(
            re.sub(r"[-_]", "", key).lower()
            in {
                "authorization",
                "xamwintent",
                "apikey",
                "xapikey",
                "privatekey",
                "password",
                "secret",
                "clientsecret",
                "refreshtoken",
                "apitoken",
                "credentials",
                "accesstoken",
                "token",
            }
            or _contains_credentials(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_contains_credentials(item) for item in value)
    return isinstance(value, str) and (
        "PRIVATE KEY-----" in value or value.lstrip().lower().startswith("bearer ")
    )


def _approval_snapshot(
    operation: ApprovedOperation, budget: Decimal, expires_at: datetime
) -> ApprovedRecord:
    from b2a_sdk import request_key

    key = request_key.for_operation(
        principal=operation.principal,
        provider_target=operation.provider_target,
        business_operation_id=operation.business_operation_id,
    )
    B2AClient.validate_caller_intent_id(operation.intent_id)
    if operation.outcome_contract is not None:
        _validate_identifier(operation.outcome_contract, "outcome contract")
    operation.arguments_json.encode("utf-8")
    if _contains_credentials(json.loads(operation.arguments_json)):
        raise ValueError("credentials cannot be stored in approved arguments")
    request = PermitRequest(
        issuer_wallet_id=operation.wallet_id,
        subject_wallet_id=operation.wallet_id,
        max_credits=budget,
        expires_at=expires_at,
        allowed_tools=[operation.tool_name],
        scopes=[f"tool:{operation.tool_name}:invoke", "billing:charge"],
        business_operation_id=operation.business_operation_id,
        outcome_contract=operation.outcome_contract,
    )
    return ApprovedRecord(
        principal=operation.principal,
        provider_target=operation.provider_target,
        business_operation_id=operation.business_operation_id,
        wallet_id=operation.wallet_id,
        tool_name=operation.tool_name,
        arguments_json=operation.arguments_json,
        intent_id=operation.intent_id,
        permit_request_json=_canonical_arguments_json(request.to_payload()),
        permit_idempotency_key=f"permit-{key}",
        idempotency_key=key,
        permit_id=None,
        dispatch_started=False,
        receipt_id=None,
        outcome=None,
    )


def _retryable_denial(error: APIError, record: ApprovedRecord) -> str | None:
    """Recognize only correlated MCP responses that precede a possible send."""
    envelope = error.payload
    rpc_error = envelope.get("error")
    if (
        envelope.get("id") != record.idempotency_key
        or not isinstance(rpc_error, dict)
        or rpc_error.get("message") != error.detail
    ):
        return None
    data = rpc_error.get("data", {})
    if not isinstance(data, dict):
        return None
    receipt = data.get("receipt")
    if rpc_error.get("code") == -32005 and error.detail in _APPROVAL_PAUSES and receipt is None:
        return error.detail
    # The SDK checked the receipt wallet, tool and permit. The gateway
    # decides whether a stored denial can be released on same-key retry.
    if (
        rpc_error.get("code") == -32003
        and isinstance(receipt, dict)
        and receipt.get("outcome") == "denied"
        and receipt.get("reason_code") == "permit_expired"
        and not any(
            receipt.get(k) for k in ("ledger_entry_id", "dispatch_attempt_id", "approval_id")
        )
        and Decimal(str(receipt["credits_charged"])).is_zero()
    ):
        return "permit_expired"
    return None


def _permit_from_payload(payload: Mapping[str, Any]) -> PermitRequest:
    values = dict(payload)
    values["max_credits"] = Decimal(values["max_credits"])
    values["expires_at"] = datetime.fromisoformat(values["expires_at"])
    return PermitRequest(**values)


class GovernedToolRunner:
    """Run OpenAI tool calls as governed permit → invoke → receipt actions.

    Args:
        client: connected :class:`B2AClient` (wallet-scoped API key).
        wallet_id: the wallet every call is metered against.
        run_id: a stable identifier for this agent run (an OpenAI response id,
            thread id, or your own job id). It scopes the per-tool permit key,
            so it must be the *same* string when a crashed run is resumed. A
            new run with new tool-call IDs is needed for work requiring fresh
            permits after expiry; recorded calls remain bound to their run.
        key_store: where operation and permit records persist. Defaults to
            in-memory, which is only safe for runs that are never resumed.
        permit_budget / permit_ttl_minutes: the shape of each auto-issued permit.
    """

    def __init__(
        self,
        client: B2AClient,
        *,
        wallet_id: str,
        run_id: str,
        key_store: OperationKeyStore | None = None,
        permit_budget: Decimal = Decimal(100),
        permit_ttl_minutes: int = 30,
    ) -> None:
        if not isinstance(run_id, str):
            raise TypeError("run_id must be a string")
        _validate_identifier(run_id, "run_id")
        if not isinstance(wallet_id, str):
            raise TypeError("wallet_id must be a string")
        if not wallet_id.strip():
            raise ValueError("wallet_id must be a non-blank string")
        if isinstance(permit_budget, bool) or not isinstance(permit_budget, Decimal | int):
            raise TypeError("permit_budget must be a positive Decimal")
        if not isinstance(permit_budget, Decimal):
            permit_budget = Decimal(permit_budget)
        if not _credit_amount_is_issuable(permit_budget):
            raise ValueError("permit_budget must be a positive amount the trust plane can store")
        if (
            isinstance(permit_ttl_minutes, bool)
            or not isinstance(permit_ttl_minutes, int)
            or permit_ttl_minutes <= 0
        ):
            raise ValueError("permit_ttl_minutes must be a positive integer")
        self._client = client
        self._wallet_id = wallet_id
        self._run_id = run_id
        self._key_store: OperationKeyStore = key_store or InMemoryOperationKeyStore()
        self._permit_budget = permit_budget
        self._permit_ttl = timedelta(minutes=permit_ttl_minutes)
        self._functions: dict[str, str] = {}  # OpenAI function name -> MCP tool name

    # -- tool definitions --------------------------------------------------

    def register_tool(
        self,
        tool_name: str,
        *,
        description: str,
        parameters: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Return an OpenAI function-tool definition for a governed MCP tool.

        The returned dict goes straight into ``tools=[...]``. The function
        name is the MCP tool name made OpenAI-legal; the runner maps it back.
        """
        self.permit_key_for(tool_name)
        function_name = function_name_for(tool_name)
        existing = self._functions.get(function_name)
        if existing is not None and existing != tool_name:
            raise ValueError(
                f"function name {function_name!r} already maps to tool {existing!r}; "
                f"cannot also map it to {tool_name!r}"
            )
        self._functions[function_name] = tool_name
        return {
            "type": "function",
            "function": {
                "name": function_name,
                "description": description,
                "parameters": (
                    dict(parameters) if parameters else {"type": "object", "properties": {}}
                ),
            },
        }

    def tool_name_for(self, function_name: str) -> str:
        try:
            return self._functions[function_name]
        except KeyError:
            raise ValueError(f"function {function_name!r} is not registered") from None

    def permit_key_for(self, tool_name: str) -> str:
        _validate_identifier(tool_name, "tool name")
        return _validate_identifier(
            f"{_PERMIT_KEY_PREFIX}{self._run_id}-{tool_name}", "permit idempotency key"
        )

    # -- execution ---------------------------------------------------------

    async def run(self, tool_call: Any) -> GovernedToolResult:
        """Execute one tool call as one governed action.

        Retrying the same tool call, the same id and the same JSON arguments,
        reuses the recorded key and permit, so the trust plane replays the
        original receipt instead of charging again.
        """
        call = normalize_tool_call(tool_call)
        tool_name = self.tool_name_for(call.name)
        arguments_json = _canonical_arguments_json(call.arguments)
        operation_key = operation_key_for(call.id)
        permit_key = self.permit_key_for(tool_name)

        record = self._key_store.get_operation(call.id)
        if record is None:
            record = OperationRecord(
                tool_call_id=call.id,
                tool_name=tool_name,
                idempotency_key=operation_key,
                permit_idempotency_key=permit_key,
                wallet_id=self._wallet_id,
                arguments_json=arguments_json,
            )
        elif record.tool_name != tool_name:
            raise ValueError(
                f"tool call {call.id!r} was first recorded for tool {record.tool_name!r}; "
                f"refusing to replay it as {tool_name!r}"
            )
        if (
            record.tool_call_id != call.id
            or record.idempotency_key != operation_key
            or record.permit_idempotency_key != permit_key
        ):
            raise ValueError("recorded operation identity does not match this call, run, and tool")
        if record.wallet_id is not None and record.wallet_id != self._wallet_id:
            raise ValueError("operation was recorded for a different wallet")
        # Canonical text, not Python equality: True == 1 would hide a new body.
        if record.arguments_json is not None and record.arguments_json != arguments_json:
            raise ValueError(
                f"tool call {call.id!r} was first recorded with different arguments; "
                "refusing to replay it as a different action"
            )

        permit = self._key_store.get_permit(record.permit_idempotency_key)
        if permit is not None:
            if permit.permit_idempotency_key != permit_key or permit.tool_name != tool_name:
                raise ValueError("recorded permit identity does not match this run and tool")
            if (
                record.permit_id is not None
                and permit.permit_id is not None
                and record.permit_id != permit.permit_id
            ):
                raise ValueError("recorded permit identity does not match this run and tool")
            if permit.request_payload is not None:
                if any(
                    permit.request_payload.get(field) != self._wallet_id
                    for field in ("issuer_wallet_id", "subject_wallet_id")
                ):
                    raise ValueError("permit request was recorded for a different wallet")
            elif permit.permit_id is None:
                raise ValueError(
                    "incomplete legacy permit has no request snapshot; cannot safely resume"
                )

        # Durable before any network call, after local validation succeeds.
        self._key_store.put_operation(record)
        permit_id = await self._ensure_permit(record, permit)
        if record.arguments_json is None:
            # Legacy records have no argument snapshot. The server still
            # rejects a changed body once it has seen the original call.
            invoke_arguments = call.arguments
        else:
            invoke_arguments = json.loads(record.arguments_json)
        result = await self._client.invoke_tool(
            tool_name,
            invoke_arguments,
            wallet_id=self._wallet_id,
            permit_id=permit_id,
            idempotency_key=record.idempotency_key,
        )
        receipt = result.receipt
        if (
            receipt.tool != tool_name
            or receipt.wallet_id != self._wallet_id
            or receipt.permit_id != permit_id
        ):
            raise ValueError("receipt does not match this wallet, tool, and permit")
        if record.receipt_id is not None and record.receipt_id != receipt.receipt_id:
            raise ValueError("receipt does not match the recorded action")
        record.receipt_id = receipt.receipt_id
        self._key_store.put_operation(record)
        return GovernedToolResult(
            tool_call_id=call.id,
            tool_name=tool_name,
            idempotency_key=record.idempotency_key,
            result=result,
        )

    async def run_approved(
        self,
        tool_call: Any,
        *,
        operation: ApprovedOperation | None,
        get_intent: Callable[[ApprovedRecord], Awaitable[str | None]],
    ) -> GovernedToolResult | RecoveryRequired:
        """Execute only the issuer's saved approval, even across model replans.

        The callback must verify the issuer's records and return a signed grant
        bound to this permit. Only the current invocation sees the header.
        """
        store = self._key_store
        if operation is None:
            return RecoveryRequired("missing_approval")
        if not isinstance(store, ApprovedOperationStore):
            return RecoveryRequired("durable_store_required")
        try:
            call = normalize_tool_call(tool_call)
            if (
                operation.wallet_id != self._wallet_id
                or operation.tool_name != self.tool_name_for(call.name)
                or operation.arguments_json != _canonical_arguments_json(call.arguments)
            ):
                return RecoveryRequired("approval_mismatch")
            candidate = _approval_snapshot(
                operation, self._permit_budget, datetime.now(UTC) + self._permit_ttl
            )
        except (ValueError, TypeError):
            return RecoveryRequired("invalid_approval")
        except (ImportError, AttributeError):
            return RecoveryRequired("sdk_upgrade_required")

        # Both keys and the entire permit body are durable before issuance.
        # Rebuild with the winning budget and expiry, never the new runner's.
        try:
            record = store.reserve_approved(candidate)
            request = _permit_from_payload(json.loads(record.permit_request_json))
            expected = _approval_snapshot(operation, request.max_credits, request.expires_at)
        except (KeyError, TypeError, ValueError, InvalidOperation):
            return RecoveryRequired("invalid_snapshot")
        if record.initial() != expected:
            return RecoveryRequired("snapshot_conflict")
        if (
            record.dispatch_started
            and not record.retry_reason
            and not (record.receipt_id and record.outcome == "success")
        ):
            return RecoveryRequired("dispatch_unresolved", record)

        if record.permit_id is None:
            try:
                permit = await self._client.create_permit(
                    request, idempotency_key=record.permit_idempotency_key
                )
            except (APIError, TransportError):
                return RecoveryRequired("permit_unresolved", record)
            if (
                permit.issuer_wallet_id != record.wallet_id
                or permit.subject_wallet_id != record.wallet_id
                or permit.allowed_tools != [record.tool_name]
                or permit.business_operation_id != record.business_operation_id
                or permit.outcome_contract != request.outcome_contract
            ):
                return RecoveryRequired("permit_mismatch", record)
            issued = replace(record, permit_id=permit.permit_id)
            if not store.advance_approved(record, issued):
                return RecoveryRequired("concurrent_update", record)
            record = issued

        try:
            grant = await get_intent(record)
        except (APIError, TransportError, OSError):
            # Issuer errors can contain credentials. Do not attach them to
            # recovery records. Cancellation still propagates.
            return RecoveryRequired("grant_unavailable", record)
        if not isinstance(grant, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,8192}", grant):
            return RecoveryRequired("grant_required", record)

        if not record.dispatch_started or record.retry_reason:
            # Consume any confirmed pause atomically before the next attempt.
            # A crash after this write could mean a send. Never infer failure
            # from a missing receipt, or let a second worker race the send.
            started = replace(record, dispatch_started=True, retry_reason=None)
            if not store.advance_approved(record, started):
                return RecoveryRequired("concurrent_update", record)
            record = started
        assert record.permit_id is not None
        try:
            result = await self._client.invoke_tool(
                record.tool_name,
                json.loads(record.arguments_json),
                wallet_id=record.wallet_id,
                permit_id=record.permit_id,
                idempotency_key=record.idempotency_key,
                intent_id=record.intent_id,
                intent=grant,
            )
        except DeliveryUncertainError as exc:
            if record.receipt_id is None:
                uncertain = replace(record, receipt_id=exc.receipt_id, outcome="delivery_uncertain")
                if store.advance_approved(record, uncertain):
                    record = uncertain
            return RecoveryRequired("dispatch_unresolved", record)
        except APIError as exc:
            reason = _retryable_denial(exc, record)
            if reason is not None and record.receipt_id is None:
                paused = replace(record, retry_reason=reason)
                if store.advance_approved(record, paused):
                    return RecoveryRequired(reason, paused)
            return RecoveryRequired("dispatch_unresolved", record)
        except TransportError:
            return RecoveryRequired("dispatch_unresolved", record)

        # The SDK checks the receipt wallet, permit and tool. A replay must
        # additionally match the original receipt.
        receipt = result.receipt
        commitments = receipt.raw.get("constraints_evaluated", {})
        if (
            not isinstance(commitments, dict)
            or commitments.get("business_operation_id", record.business_operation_id)
            != record.business_operation_id
            or (
                record.receipt_id is not None
                and (record.receipt_id != receipt.receipt_id or record.outcome != receipt.outcome)
            )
        ):
            return RecoveryRequired("receipt_mismatch", record)
        completed = replace(record, receipt_id=receipt.receipt_id, outcome=receipt.outcome)
        if completed != record and not store.advance_approved(record, completed):
            return RecoveryRequired("concurrent_update", record)
        if receipt.outcome != "success":
            return RecoveryRequired("dispatch_unresolved", completed)
        return GovernedToolResult(call.id, record.tool_name, record.idempotency_key, result)

    async def run_all(self, tool_calls: Iterable[Any]) -> list[GovernedToolResult]:
        """Execute a message's tool calls in order; each is its own action."""
        return [await self.run(tool_call) for tool_call in tool_calls]

    async def _ensure_permit(self, record: OperationRecord, permit: PermitRecord | None) -> str:
        if record.permit_id:
            return record.permit_id
        if permit is None:
            # Fixed and persisted before the request so every later attempt
            # under this key sends the identical body.
            request = PermitRequest(
                issuer_wallet_id=self._wallet_id,
                subject_wallet_id=self._wallet_id,
                max_credits=self._permit_budget,
                expires_at=datetime.now(UTC) + self._permit_ttl,
                allowed_tools=[record.tool_name],
                scopes=[f"tool:{record.tool_name}:invoke", "billing:charge"],
            )
            permit = PermitRecord(
                permit_idempotency_key=record.permit_idempotency_key,
                tool_name=record.tool_name,
                expires_at=request.expires_at.isoformat(),
                request_payload=request.to_payload(),
            )
            self._key_store.put_permit(permit)
        if permit.permit_id is None:
            if permit.request_payload is None:
                raise ValueError(
                    "incomplete legacy permit has no request snapshot; cannot safely resume"
                )
            request = _permit_from_payload(permit.request_payload)
            created = await self._client.create_permit(
                request, idempotency_key=permit.permit_idempotency_key
            )
            permit.permit_id = created.permit_id
            self._key_store.put_permit(permit)
        record.permit_id = permit.permit_id
        self._key_store.put_operation(record)
        return permit.permit_id


__all__ = [
    "MAX_IDEMPOTENCY_KEY_LENGTH",
    "ApprovedOperation",
    "ApprovedOperationStore",
    "ApprovedRecord",
    "GovernedToolResult",
    "GovernedToolRunner",
    "InMemoryOperationKeyStore",
    "JsonFileOperationKeyStore",
    "OperationKeyStore",
    "OperationRecord",
    "PermitRecord",
    "RecoveryRequired",
    "ToolCall",
    "function_name_for",
    "normalize_tool_call",
    "operation_key_for",
]
